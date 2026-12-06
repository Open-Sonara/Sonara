"""B1 (identity): recording matching (§51.10). Matches expected recordings (``identity_key``) to owned tracks and
stores them in ``recording_matches`` with state, confidence, method and evidence. Identifier joins first (MusicBrainz
recording id, ISRC, provider ids, fingerprints, checksums), set-based; ``services/matching.py`` scoring with its
version veto for the rest. Title similarity alone never verifies; covers, remixes and other versions never satisfy an
original unless the requirement allows substitution. Ownership, not availability, decides (trap T8). Reviewed matches
(``reviewed_at``) are never changed by automatic matching.

States: ``verified`` (an identifier: MusicBrainz recording or release-track id, ISRC, the provider's track id; or a
person's confirmation), ``high_confidence`` (the scoring's automatic band with corroboration: a matching length or the
same disc and position on the owned edition), ``review`` (the automatic band without corroboration), ``possible``
(the review band), ``conflicting`` (one track that would be two positions of one edition), ``rejected`` (a person's
decision, never offered again). Verified and high-confidence matches make a recording owned; the others leave it
``unverified`` until someone decides.

A MusicBrainz release-track id read from an ID3 "MusicBrainz Release Track Id" tag ends up in
``tracks.musicbrainz_recording_id`` (trap T1). Release-track and recording ids never collide, so such a track never
matches a wrong recording; it matches the catalog position whose ``musicbrainz_track_id`` it is (method
``musicbrainz_track_id``), which is just as exact.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Collection,
    CollectionRequirement,
    RecordingMatch,
    RecordingVersionAssignment,
    RecordingVersionType,
    ReleaseEdition,
    ReleaseEditionTrack,
    Track,
    TrackExternalId,
    TrackRelease,
    User,
)
from sonara.services import matching as engine
from sonara.services.collections import keys
from sonara.services.library.text import search_key, version_tags

OWNING = ("verified", "high_confidence")
UNVERIFIED = ("review", "possible", "conflicting")
REVIEWABLE = ("review", "possible", "conflicting")
CANDIDATES_PER_RECORDING = 8
MAX_SCORED = (
    3000  # expected recordings scored against the whole library per call (identifier joins have no cap)
)
_RANK = {"verified": 6, "high_confidence": 5, "review": 4, "possible": 3, "conflicting": 2, "rejected": 0}


@dataclass(slots=True)
class Expected:
    """An expected recording as matching sees it (from a tracklist position or a requirement)."""

    identity_key: str
    title: str
    artists: tuple[str, ...] = ()
    length_ms: int | None = None
    isrcs: tuple[str, ...] = ()
    musicbrainz_recording_id: str | None = None
    musicbrainz_track_id: str | None = None
    disc_number: int | None = None
    position: int | None = None
    album_title: str | None = None
    edition_id: uuid.UUID | None = None
    edition_track_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    provider_ids: tuple[tuple[str, str], ...] = ()
    # the owned album this position belongs to (the edition's album): its tracks are the first candidates
    context_album_id: uuid.UUID | None = None
    # version slugs this expected recording may be (a version set wants nightcore; an original wants none)
    versions: frozenset[str] = frozenset()


@dataclass(slots=True)
class Found:
    track_id: uuid.UUID
    state: str
    confidence: float
    method: str
    evidence: dict[str, Any] = field(default_factory=dict)
    reviewed: bool = False
    origin: str = "auto"
    match_id: uuid.UUID | None = None


def best(found: Iterable[Found]) -> Found | None:
    """The match that decides: the strongest state, then the highest confidence (rejected never decides)."""
    usable = [f for f in found if f.state != "rejected"]
    if not usable:
        return None
    return max(usable, key=lambda f: (_RANK.get(f.state, 0), f.reviewed, f.confidence))


# --- expected recordings from the catalog ----------------------------------------------------------------------


def edition_expected(db: Session, edition: ReleaseEdition) -> list[Expected]:
    """The positions of an edition's tracklist as expected recordings (their owned album as context)."""
    rows = list(db.scalars(select(ReleaseEditionTrack).where(ReleaseEditionTrack.edition_id == edition.id)
                           .order_by(ReleaseEditionTrack.disc_number, ReleaseEditionTrack.position)))  # fmt: skip
    provider_ids = provider_track_ids(edition)
    return [expected_from_position(row, edition, provider_ids) for row in rows]


def provider_track_ids(edition: ReleaseEdition) -> dict[tuple[int, int], list[tuple[str, str]]]:
    """``(disc, position) -> [(provider, track id)]`` from the edition's provenance (stored by ``store_release``)."""
    out: dict[tuple[int, int], list[tuple[str, str]]] = defaultdict(list)
    for provider, info in (edition.provenance or {}).items():
        if not isinstance(info, dict):
            continue
        for slot, track_id in (info.get("tracks") or {}).items():
            disc, _, pos = str(slot).partition(":")
            if disc.isdigit() and pos.isdigit() and track_id:
                out[(int(disc), int(pos))].append((str(provider), str(track_id)))
    return out


def expected_from_position(row: ReleaseEditionTrack, edition: ReleaseEdition,
                           provider_ids: dict[tuple[int, int], list[tuple[str, str]]] | None = None) -> Expected:  # fmt: skip
    return Expected(
        identity_key=row.identity_key, title=row.title, artists=tuple(a for a in [row.artist_name or edition.artist_name] if a),
        length_ms=row.length_ms, isrcs=tuple(row.isrcs or ([row.isrc] if row.isrc else [])),
        musicbrainz_recording_id=str(row.musicbrainz_recording_id) if row.musicbrainz_recording_id else None,
        musicbrainz_track_id=str(row.musicbrainz_track_id) if row.musicbrainz_track_id else None,
        disc_number=row.disc_number, position=row.position, album_title=edition.title, edition_id=edition.id,
        edition_track_id=row.id, external_recording_id=row.external_recording_id,
        provider_ids=tuple((provider_ids or {}).get((row.disc_number, row.position), ())),
        context_album_id=edition.album_id, versions=frozenset(version_tags(row.title)),
    )  # fmt: skip


def expected_for_identities(db: Session, identity_keys: Iterable[str]) -> list[Expected]:
    """Expected recordings for identity keys, described by a tracklist position that has them (preferring an edition
    linked to an owned album) or else by a requirement."""
    wanted = list(dict.fromkeys(identity_keys))
    if not wanted:
        return []
    out: dict[str, Expected] = {}
    rows = db.execute(select(ReleaseEditionTrack, ReleaseEdition).join(
        ReleaseEdition, ReleaseEdition.id == ReleaseEditionTrack.edition_id).where(
        in_values(ReleaseEditionTrack.identity_key, wanted)).order_by(
        ReleaseEdition.album_id.is_(None), ReleaseEdition.release_year.nulls_last())).all()  # fmt: skip
    for row, edition in rows:
        if row.identity_key not in out:
            out[row.identity_key] = expected_from_position(row, edition, provider_track_ids(edition))
    missing = [k for k in wanted if k not in out]
    if missing:
        reqs = db.scalars(select(CollectionRequirement).where(in_values(CollectionRequirement.identity_key, missing))
                          .order_by(CollectionRequirement.created_at))  # fmt: skip
        for req in reqs:
            if req.identity_key in out:
                continue
            out[req.identity_key] = expected_from_requirement(req)
    return [out[k] for k in wanted if k in out]


def expected_from_requirement(req: CollectionRequirement) -> Expected:
    identity = req.identity_key
    kind = keys.kind_of(identity)
    value = identity.split(":", 1)[1] if ":" in identity else ""
    allowed = req.version_constraint.get("allowed") if isinstance(req.version_constraint, dict) else None
    return Expected(
        identity_key=identity, title=req.title or "", artists=tuple(a for a in [req.artist_name] if a),
        length_ms=req.length_ms, isrcs=(value,) if kind == "isrc" else (),
        musicbrainz_recording_id=value if kind == "mbrec" else None, disc_number=req.disc_number,
        position=req.position, album_title=req.release_title, edition_id=req.edition_id,
        edition_track_id=req.edition_track_id, external_recording_id=req.external_recording_id,
        versions=frozenset(version_tags(req.title)) | frozenset(a for a in allowed or [] if isinstance(a, str)),
    )  # fmt: skip


# --- the matcher ---------------------------------------------------------------------------------------------------


def _derivative_slugs(db: Session) -> list[str]:
    return list(db.scalars(select(RecordingVersionType.slug).where(
        RecordingVersionType.category.notin_(("original", "release")))))  # fmt: skip


def _versions_of(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, set[str]]:
    """Derivative versions (cover, nightcore, remix, live…) assigned to tracks (not rejected)."""
    out: dict[uuid.UUID, set[str]] = defaultdict(set)
    if not track_ids:
        return out
    slugs = _derivative_slugs(db)
    for track_id, slug in db.execute(select(RecordingVersionAssignment.track_id, RecordingVersionAssignment.version_slug)
                                     .where(in_values(RecordingVersionAssignment.track_id, track_ids),
                                            RecordingVersionAssignment.status != "rejected",
                                            RecordingVersionAssignment.version_slug.in_(slugs))):  # fmt: skip
        out[track_id].add(slug)
    return out


def _title_and_assigned_versions(db: Session, track_ids: Iterable[uuid.UUID],
                                 derivative: frozenset[str]) -> dict[uuid.UUID, frozenset[str]]:  # fmt: skip
    """Derivative versions of tracks in the §48 vocabulary: written in their titles or assigned (not rejected)."""
    from sonara.services.versions.detect import parse

    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return {}
    out: dict[uuid.UUID, set[str]] = {}
    for track_id, title in db.execute(select(Track.id, Track.title).where(in_values(Track.id, ids))):
        out[track_id] = set(parse(title).slugs) & derivative
    for track_id, slugs in _versions_of(db, ids).items():
        out.setdefault(track_id, set()).update(slugs)
    return {k: frozenset(v) for k, v in out.items()}


def _candidate(track: Track) -> engine.Candidate:
    return engine.Candidate(title=track.title, artists=[a.name for a in track.display_artists],
                            album=track.album.title if track.album else None, duration_ms=track.duration_ms,
                            isrc=track.isrc, musicbrainz_recording_id=str(track.musicbrainz_recording_id)
                            if track.musicbrainz_recording_id else None, explicit=track.explicit,
                            version_tags=list(track.version_tags or []), track_id=track.id)  # fmt: skip


def _load_tracks(db: Session, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Track]:
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    stmt = select(Track).where(in_values(Track.id, wanted)).options(selectinload(Track.artist_links))
    return {t.id: t for t in db.scalars(stmt).unique()}


def _album_positions(
    db: Session, album_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[uuid.UUID, tuple[int, int]]]:
    """Owned tracks of these albums (their own and merged appearances) with their (disc, number)."""
    out: dict[uuid.UUID, dict[uuid.UUID, tuple[int, int]]] = defaultdict(dict)
    if not album_ids:
        return out
    for track_id, album_id, disc, number in db.execute(
        select(Track.id, Track.album_id, Track.disc_number, Track.track_number).where(in_values(Track.album_id, album_ids))
    ):  # fmt: skip
        if album_id is not None:
            out[album_id][track_id] = (int(disc or 1), int(number or 0))
    rows = db.execute(select(TrackRelease.track_id, TrackRelease.album_id, TrackRelease.disc_number,
                             TrackRelease.track_number).join(Track, Track.id == TrackRelease.track_id)
                      .where(in_values(TrackRelease.album_id, album_ids)))  # fmt: skip
    for track_id, album_id, disc, number in rows:
        out[album_id].setdefault(track_id, (int(disc or 1), int(number or 0)))
    return out


def _library_candidates(
    db: Session, item: Expected, *, limit: int = CANDIDATES_PER_RECORDING
) -> list[uuid.UUID]:
    """Owned tracks that could be this recording by title and artist (a trigram on ``search_text``). Unlike
    ``matching.find_candidates`` this never filters on ``Track.available``: an owned recording whose file is
    unreachable is still owned (trap T8)."""
    query = search_key(" ".join([engine.core_title(item.title), *item.artists[:1]]))
    if not query:
        return []
    stmt = (select(Track.id).where(Track.search_text.op("%>")(query))
            .order_by(func.word_similarity(query, Track.search_text).desc()).limit(limit))  # fmt: skip
    return list(db.scalars(stmt))


def _identifier_hits(db: Session, items: list[Expected]) -> dict[str, list[tuple[uuid.UUID, str]]]:
    """Set-based identifier joins: ``identity -> [(track, method)]``."""
    hits: dict[str, list[tuple[uuid.UUID, str]]] = defaultdict(list)
    by_mbrec: dict[str, list[str]] = defaultdict(list)
    by_mbtrack: dict[str, list[str]] = defaultdict(list)
    by_isrc: dict[str, list[str]] = defaultdict(list)
    by_provider: dict[tuple[str, str], list[str]] = defaultdict(list)
    for item in items:
        if item.musicbrainz_recording_id and (u := keys.norm_uuid(item.musicbrainz_recording_id)):
            by_mbrec[u].append(item.identity_key)
        if item.musicbrainz_track_id and (u := keys.norm_uuid(item.musicbrainz_track_id)):
            by_mbtrack[u].append(item.identity_key)
        for code in item.isrcs:
            if norm := keys.norm_isrc(code):
                by_isrc[norm].append(item.identity_key)
        for pair in item.provider_ids:
            by_provider[pair].append(item.identity_key)
    mb_ids = [uuid.UUID(u) for u in {*by_mbrec, *by_mbtrack}]
    if mb_ids:
        for track_id, mbid in db.execute(select(Track.id, Track.musicbrainz_recording_id)
                                         .where(in_values(Track.musicbrainz_recording_id, mb_ids))):  # fmt: skip
            text = str(mbid)
            for identity in by_mbrec.get(text, ()):
                hits[identity].append((track_id, "musicbrainz_recording_id"))
            for identity in by_mbtrack.get(text, ()):
                hits[identity].append((track_id, "musicbrainz_track_id"))
    if by_isrc:
        for track_id, isrc in db.execute(
            select(Track.id, Track.isrc).where(in_values(Track.isrc, list(by_isrc)))
        ):
            for identity in by_isrc.get(str(isrc).upper(), ()):
                hits[identity].append((track_id, "isrc"))
    if by_provider:
        pairs = list(by_provider)
        for start in range(0, len(pairs), 500):
            chunk = pairs[start : start + 500]
            rows = db.execute(select(TrackExternalId.track_id, TrackExternalId.provider, TrackExternalId.external_id)
                              .where(tuple_(TrackExternalId.provider, TrackExternalId.external_id).in_(chunk)))  # fmt: skip
            for track_id, provider, external_id in rows:
                for identity in by_provider.get((provider, external_id), ()):
                    hits[identity].append((track_id, f"{provider}_id"))
    return hits


def _ref(item: Expected) -> engine.TrackRef:
    return engine.TrackRef(title=item.title, artists=item.artists, album=item.album_title, duration_ms=item.length_ms,
                           isrc=item.isrcs[0] if item.isrcs else None,
                           musicbrainz_recording_id=item.musicbrainz_recording_id)  # fmt: skip


def _scored(item: Expected, track: Track, versions: set[str], slot: tuple[int, int] | None,
            thresholds: engine.Thresholds) -> Found | None:  # fmt: skip
    """Score one candidate: None when it can't be this recording (too different, or another version)."""
    other = versions - item.versions
    if other:
        return None  # a cover, nightcore, remix… never stands in for a recording that isn't one (§51.15)
    result = engine.score(_ref(item), _candidate(track))
    factors = dict(result.factors)
    if factors.get("version_mismatch") or result.score < thresholds.review:
        return None
    same_slot = bool(slot and item.position and slot == (int(item.disc_number or 1), int(item.position)))
    if same_slot:
        factors["same_position"] = True
    delta = factors.get("duration_delta_s")
    corroborated = same_slot or (isinstance(delta, int) and delta <= 5)
    if result.score >= thresholds.auto:
        state = "high_confidence" if corroborated else "review"
    else:
        state = "possible"
    confidence = round(min(result.score + (3 if same_slot else 0), 100) / 100.0, 3)
    return Found(track.id, state, confidence, "score", {"factors": factors, "score": result.score})


def find(db: Session, items: list[Expected], *, library: bool = True, candidates: Iterable[uuid.UUID] = (),
         thresholds: engine.Thresholds | None = None, identifier_veto: bool = False,
         unscored: set[str] | None = None) -> dict[str, list[Found]]:  # fmt: skip
    """Matches for expected recordings, without writing anything: identifier joins, then scoring against the
    owned album of each position, the ``candidates`` given and (``library``) the library by title. Reviewed matches
    stored for these recordings win; rejected pairs are never proposed. ``identity -> [Found]`` best first.

    Phase 38 (Sonara Migration), both off by default so Collections behaves as before: with ``identifier_veto`` an
    identifier hit on a track of another version (a nightcore edit or a live recording carrying the original's
    ISRC; ``Expected.versions`` then holds §48 version slugs) is ``conflicting`` instead of ``verified``, and scoring
    still looks for the right one. ``unscored`` collects the requested recordings that went unscored against the
    library because the call passed ``MAX_SCORED`` (so a caller never mistakes "not looked for" for "not found")."""
    thresholds = thresholds or engine.Thresholds()
    if not items:
        return {}
    requested = {i.identity_key for i in items}
    # positions of an owned edition are decided together (a track is one of its positions): the edition's other
    # positions take part without being returned
    items = [*items, *_siblings(db, items, requested)]
    by_identity = {i.identity_key: i for i in items}
    out: dict[str, dict[uuid.UUID, Found]] = defaultdict(dict)
    rejected: set[tuple[str, uuid.UUID]] = set()
    stored = list(
        db.scalars(select(RecordingMatch).where(in_values(RecordingMatch.identity_key, list(by_identity))))
    )
    for row in stored:
        if row.reviewed_at is not None:
            if row.state == "rejected":
                rejected.add((row.identity_key, row.track_id))
            else:
                out[row.identity_key][row.track_id] = Found(row.track_id, row.state, row.confidence or 1.0,
                                                            row.method or "user", dict(row.evidence or {}), True,
                                                            row.origin, row.id)  # fmt: skip
    identifier_hits = _identifier_hits(db, items)
    derivative: frozenset[str] = frozenset()
    hit_versions: dict[uuid.UUID, frozenset[str]] = {}
    if identifier_veto and identifier_hits:
        derivative = frozenset(_derivative_slugs(db))
        hit_versions = _title_and_assigned_versions(db, {t for pairs in identifier_hits.values() for t, _ in pairs},
                                                    derivative)  # fmt: skip
    for identity, hits in identifier_hits.items():
        for track_id, method in hits:
            if (identity, track_id) in rejected or track_id in out[identity]:
                continue
            if identifier_veto:
                expected = frozenset(by_identity[identity].versions) & derivative
                found_versions = hit_versions.get(track_id, frozenset())
                if expected != found_versions:
                    out[identity][track_id] = Found(track_id, "conflicting", 0.5, method, {
                        "identifier": method, "versions": sorted(found_versions),
                        "expected_versions": sorted(expected)})  # fmt: skip
                    continue
            out[identity][track_id] = Found(track_id, "verified", 1.0, method, {"identifier": method})
    # scoring: the positions' own albums first, then given candidates and the library by title
    contexts = list({i.context_album_id for i in items if i.context_album_id})
    album_slots = _album_positions(db, contexts)
    pool: dict[str, set[uuid.UUID]] = defaultdict(set)
    extra = list(dict.fromkeys(candidates))
    scored_library = 0
    for item in items:
        if any(f.state == "verified" for f in out[item.identity_key].values()):
            continue
        if item.context_album_id:
            pool[item.identity_key] |= set(album_slots.get(item.context_album_id, {}))
        pool[item.identity_key] |= set(extra)
        if library and not item.context_album_id and item.title:
            if scored_library < MAX_SCORED:
                scored_library += 1
                pool[item.identity_key] |= set(_library_candidates(db, item))
            elif unscored is not None and item.identity_key in requested:
                unscored.add(item.identity_key)
    tracks = _load_tracks(db, {t for ids in pool.values() for t in ids})
    versions = _versions_of(db, list(tracks))
    # a track verified as one position of an edition (an identifier, a person) is no candidate for its others
    claimed: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for item in items:
        if item.edition_id is not None:
            claimed[item.edition_id] |= {
                t for t, f in out[item.identity_key].items() if f.state == "verified"
            }
    proposals: list[tuple[str, Found]] = []
    for identity, track_ids in pool.items():
        item = by_identity[identity]
        slots = album_slots.get(item.context_album_id, {}) if item.context_album_id else {}
        for track_id in track_ids:
            track = tracks.get(track_id)
            if track is None or (identity, track_id) in rejected or track_id in out[identity]:
                continue
            if item.edition_id is not None and track_id in claimed[item.edition_id]:
                continue
            proposal = _scored(item, track, versions.get(track_id, set()), slots.get(track_id), thresholds)
            if proposal is not None:
                proposals.append((identity, proposal))
    for identity, proposal in _resolve_positions(proposals, by_identity):
        out[identity].setdefault(proposal.track_id, proposal)
    return {identity: sorted(matches.values(), key=lambda f: (-_RANK.get(f.state, 0), -f.confidence))
            for identity, matches in out.items() if matches and identity in requested}  # fmt: skip


def _siblings(db: Session, items: list[Expected], requested: set[str]) -> list[Expected]:
    """The other positions of the owned editions some of ``items`` belong to."""
    editions = {i.edition_id for i in items if i.edition_id and i.context_album_id}
    if not editions:
        return []
    out: list[Expected] = []
    for edition in db.scalars(select(ReleaseEdition).where(in_values(ReleaseEdition.id, list(editions)))):
        for sibling in edition_expected(db, edition):
            if sibling.identity_key not in requested:
                requested_context = next(
                    (i.context_album_id for i in items if i.edition_id == edition.id), None
                )
                sibling.context_album_id = requested_context or sibling.context_album_id
                out.append(sibling)
    seen: set[str] = set()
    return [s for s in out if not (s.identity_key in seen or seen.add(s.identity_key))]  # type: ignore[func-returns-value]


def _resolve_positions(
    proposals: list[tuple[str, Found]], by_identity: dict[str, Expected]
) -> list[tuple[str, Found]]:
    """A track is at most one position of an edition. Where it is a candidate for several positions of one edition
    the best keeps it: the weaker claims are dropped when the best is in the automatic band, otherwise they stay
    as possible matches; two equally strong automatic claims are both ``conflicting``."""
    claims: dict[tuple[uuid.UUID, uuid.UUID], list[tuple[str, Found]]] = defaultdict(list)
    kept: list[tuple[str, Found]] = []
    for identity, found in proposals:
        edition = by_identity[identity].edition_id
        if edition is None:
            kept.append((identity, found))
        else:
            claims[(edition, found.track_id)].append((identity, found))
    automatic = ("high_confidence", "review")
    for entries in claims.values():
        entries.sort(
            key=lambda e: (
                -e[1].confidence,
                -int(bool(e[1].evidence.get("factors", {}).get("same_position"))),
            )
        )
        top = entries[0][1]
        kept.append(entries[0])
        for identity, found in entries[1:]:
            if found.state in automatic and top.state in automatic and found.confidence >= top.confidence:
                found.state = top.state = "conflicting"
                kept.append((identity, found))
            elif top.state not in automatic:
                found.state, found.confidence = "possible", min(found.confidence, 0.8)
                kept.append((identity, found))
    return kept


def persist(db: Session, results: dict[str, list[Found]], items: list[Expected]) -> int:
    """Store automatic matches (reviewed rows are never touched; stale automatic rows of these recordings go).
    Returns how many rows were written."""
    if not items:
        return 0
    by_identity = {i.identity_key: i for i in items}
    written = 0
    now = utcnow()
    keep: dict[str, set[uuid.UUID]] = defaultdict(set)
    for identity, found in results.items():
        item = by_identity.get(identity)
        for f in found:
            keep[identity].add(f.track_id)
            if f.reviewed:
                continue
            values = {"id": uuid.uuid4(), "identity_key": identity, "track_id": f.track_id, "state": f.state,
                      "confidence": f.confidence, "method": f.method[:32], "evidence": f.evidence, "origin": "auto",
                      "edition_track_id": item.edition_track_id if item else None,
                      "external_recording_id": item.external_recording_id if item else None,
                      "created_at": now, "updated_at": now}  # fmt: skip
            stmt = insert(RecordingMatch).values(**values)
            stmt = stmt.on_conflict_do_update(
                index_elements=[RecordingMatch.identity_key, RecordingMatch.track_id],
                set_={"state": stmt.excluded.state, "confidence": stmt.excluded.confidence,
                      "method": stmt.excluded.method, "evidence": stmt.excluded.evidence,
                      "edition_track_id": func.coalesce(stmt.excluded.edition_track_id, RecordingMatch.edition_track_id),
                      "updated_at": now},
                where=RecordingMatch.reviewed_at.is_(None),
            )  # fmt: skip
            db.execute(stmt)
            written += 1
    # automatic proposals that no longer hold (the track changed, a better identifier appeared) go
    for identity in by_identity:
        stale = delete(RecordingMatch).where(
            RecordingMatch.identity_key == identity, RecordingMatch.reviewed_at.is_(None)
        )
        if keep.get(identity):
            stale = stale.where(RecordingMatch.track_id.notin_(list(keep[identity])))
        db.execute(stale.execution_options(synchronize_session=False))
    db.flush()
    return written


# --- the contract --------------------------------------------------------------------------------------------------


def match_identities(db: Session, identity_keys: list[str]) -> int:
    """Find owned tracks for these expected recordings (after a rebuild); returns the matches written."""
    total = 0
    wanted = list(dict.fromkeys(identity_keys))
    for start in range(0, len(wanted), 1000):
        items = expected_for_identities(db, wanted[start : start + 1000])
        total += persist(db, find(db, items), items)
    return total


def match_edition(db: Session, edition: ReleaseEdition) -> dict[str, list[Found]]:
    """Match an edition's tracklist and store the result (catalog refreshes, edition statistics)."""
    items = edition_expected(db, edition)
    results = find(db, items, library=True)
    persist(db, results, items)
    return results


def match_tracks(db: Session, track_ids: list[uuid.UUID]) -> int:
    """Match these tracks against open expected recordings (identifier joins, then scoring); returns the matches
    written. Used by the reconcile pass (B3) for tracks with ``collections_checked_at`` null. Affected edition
    statistics are marked dirty and the requirements of the matched recordings are re-checked (their collections'
    statistics recomputed), so the caller only resolves missing recordings."""
    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return 0
    tracks = _load_tracks(db, ids)
    identities: set[str] = set()
    mbids = [t.musicbrainz_recording_id for t in tracks.values() if t.musicbrainz_recording_id]
    isrcs = [t.isrc.upper() for t in tracks.values() if t.isrc]
    conditions = []
    if mbids:
        conditions += [in_values(ReleaseEditionTrack.musicbrainz_recording_id, mbids),
                       in_values(ReleaseEditionTrack.musicbrainz_track_id, mbids)]  # fmt: skip
    if isrcs:
        conditions += [in_values(ReleaseEditionTrack.isrc, isrcs), ReleaseEditionTrack.isrcs.overlap(isrcs)]
    if conditions:
        identities |= set(db.scalars(select(ReleaseEditionTrack.identity_key).where(or_(*conditions))))
        req_keys = [f"mbrec:{m}" for m in mbids] + [f"isrc:{i}" for i in isrcs]
        identities |= set(db.scalars(select(CollectionRequirement.identity_key)
                                     .where(in_values(CollectionRequirement.identity_key, req_keys))))  # fmt: skip
    album_ids = list({t.album_id for t in tracks.values() if t.album_id})
    album_ids += list(db.scalars(select(TrackRelease.album_id).where(in_values(TrackRelease.track_id, ids))))
    if album_ids:
        identities |= set(db.scalars(select(ReleaseEditionTrack.identity_key).join(
            ReleaseEdition, ReleaseEdition.id == ReleaseEditionTrack.edition_id).where(
            in_values(ReleaseEdition.album_id, album_ids))))  # fmt: skip
    artist_ids = list({link.artist_id for t in tracks.values() for link in t.artist_links})
    if artist_ids:
        identities |= set(db.scalars(select(CollectionRequirement.identity_key).where(
            in_values(CollectionRequirement.artist_id, artist_ids),
            CollectionRequirement.satisfaction.in_(("missing", "unverified")),
            CollectionRequirement.state == "eligible").limit(5000)))  # fmt: skip
    if not identities:
        return 0
    items = expected_for_identities(db, identities)
    # only these tracks (and the owned albums of the positions) are candidates: the rest of the library was matched
    results = find(db, items, library=False, candidates=ids)
    merged: dict[str, list[Found]] = {}
    for item in items:
        # keep what was already stored for the recording (persist would otherwise drop it as stale)
        kept = [Found(r.track_id, r.state, r.confidence or 0.0, r.method or "", dict(r.evidence or {}),
                      r.reviewed_at is not None, r.origin, r.id)
                for r in db.scalars(select(RecordingMatch).where(RecordingMatch.identity_key == item.identity_key))]  # fmt: skip
        fresh = {f.track_id: f for f in results.get(item.identity_key, [])}
        combined = {f.track_id: f for f in kept}
        combined.update({k: v for k, v in fresh.items() if not (k in combined and combined[k].reviewed)})
        merged[item.identity_key] = sorted(
            combined.values(), key=lambda f: (-_RANK.get(f.state, 0), -f.confidence)
        )
    written = persist(db, merged, items)
    _after_matching(db, [i.identity_key for i in items], [i.edition_id for i in items if i.edition_id])
    return written


def _after_matching(db: Session, identity_keys: list[str], edition_ids: list[uuid.UUID | None]) -> None:
    from sonara.services.collections import completeness, requirements

    completeness.mark_editions_dirty(db, [e for e in edition_ids if e])
    requirements.refresh_identities(db, identity_keys)


# --- review -------------------------------------------------------------------------------------------------------


def _match_out(db: Session, row: RecordingMatch, track: Track | None) -> dict[str, Any]:
    position = db.get(ReleaseEditionTrack, row.edition_track_id) if row.edition_track_id else None
    if position is None:
        position = db.scalar(select(ReleaseEditionTrack).join(ReleaseEdition, ReleaseEdition.id == ReleaseEditionTrack.edition_id)
                             .where(ReleaseEditionTrack.identity_key == row.identity_key)
                             .order_by(ReleaseEdition.album_id.is_(None)).limit(1))  # fmt: skip
    edition = db.get(ReleaseEdition, position.edition_id) if position else None
    req = None
    if position is None:
        req = db.scalar(
            select(CollectionRequirement)
            .where(CollectionRequirement.identity_key == row.identity_key)
            .limit(1)
        )
    return {
        "id": str(row.id), "identity_key": row.identity_key, "state": row.state, "confidence": row.confidence,
        "method": row.method, "evidence": row.evidence, "origin": row.origin,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
        "expected": {"title": position.title if position else (req.title if req else None),
                     "artist": (position.artist_name or (edition.artist_name if edition else None)) if position else (req.artist_name if req else None),
                     "release": edition.title if edition else (req.release_title if req else None),
                     "edition_id": str(edition.id) if edition else None,
                     "disc_number": position.disc_number if position else None,
                     "position": position.position if position else None,
                     "length_ms": position.length_ms if position else (req.length_ms if req else None),
                     "isrc": position.isrc if position else None},
        "track": {"id": str(track.id), "title": track.title, "artists": [a.name for a in track.display_artists],
                  "album": track.album.title if track.album else None,
                  "album_id": str(track.album_id) if track.album_id else None, "duration_ms": track.duration_ms,
                  "available": track.available} if track else None,
        "updated_at": row.updated_at.isoformat(),
    }  # fmt: skip


def review_page(db: Session, user: User, *, state: str = "review", collection_id: uuid.UUID | None = None,
                limit: int = 50, cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /recording-matches``: matches waiting for a decision (``review``, ``possible``, ``conflicting``),
    newest first. ``collection_id`` keeps those of a collection the person can see."""
    if state not in REVIEWABLE:
        raise ValidationFailed({"state": [f"one of {', '.join(REVIEWABLE)}"]})
    stmt = select(RecordingMatch).where(RecordingMatch.state == state, RecordingMatch.reviewed_at.is_(None))
    if collection_id is not None:
        from sonara.services.collections import access

        access.get_collection(db, user, collection_id)
        stmt = stmt.where(RecordingMatch.identity_key.in_(select(CollectionRequirement.identity_key).where(
            CollectionRequirement.collection_id == collection_id)))  # fmt: skip
    if cursor:
        at, ident = decode_cursor(cursor, 2)
        from datetime import datetime

        try:
            stmt = stmt.where(tuple_(RecordingMatch.updated_at, RecordingMatch.id)
                              < tuple_(datetime.fromisoformat(str(at)), uuid.UUID(str(ident))))  # fmt: skip
        except ValueError as exc:
            from sonara.core.errors import BadRequest

            raise BadRequest("Invalid cursor.") from exc
    rows = list(
        db.scalars(stmt.order_by(RecordingMatch.updated_at.desc(), RecordingMatch.id.desc()).limit(limit + 1))
    )
    nxt = (
        encode_cursor([rows[limit - 1].updated_at.isoformat(), str(rows[limit - 1].id)])
        if len(rows) > limit
        else None
    )
    rows = rows[:limit]
    # restricted people only see tracks they may see (ORM loader criteria)
    tracks = _load_tracks(db, [r.track_id for r in rows])
    return [_match_out(db, r, tracks.get(r.track_id)) for r in rows if r.track_id in tracks], nxt


def _decide(db: Session, user: User, match_id: uuid.UUID, state: str) -> RecordingMatch:
    row = db.get(RecordingMatch, match_id)
    if row is None or db.scalar(select(Track.id).where(Track.id == row.track_id)) is None:
        raise NotFound("Match not found.")
    row.state, row.origin = state, "user"
    row.confidence = 1.0 if state == "verified" else row.confidence
    row.reviewed_by_id, row.reviewed_at = user.id, utcnow()
    if state == "verified":
        row.evidence = {**(row.evidence or {}), "confirmed_by": str(user.id)}
    db.flush()
    _after_matching(db, [row.identity_key], [])
    return row


def confirm(db: Session, user: User, match_id: uuid.UUID) -> RecordingMatch:
    """``POST /recording-matches/{id}/confirm``: verified by a person (``origin`` user, ``reviewed_at``)."""
    row = _decide(db, user, match_id, "verified")
    _history(db, row, "requirement_matched", user)
    return row


def reject(db: Session, user: User, match_id: uuid.UUID) -> RecordingMatch:
    """``POST /recording-matches/{id}/reject``: never offered again for this recording; never deletes media."""
    return _decide(db, user, match_id, "rejected")


def _history(db: Session, row: RecordingMatch, action: str, user: User) -> None:
    from sonara.services.collections import history

    collections = db.scalars(select(Collection).join(CollectionRequirement, CollectionRequirement.collection_id
                                                     == Collection.id).where(
        CollectionRequirement.identity_key == row.identity_key).distinct().limit(50))  # fmt: skip
    for collection in collections:
        history.record(db, collection, action, actor_id=user.id, verified=True, merge=True,
                       details={"identity_key": row.identity_key, "track_id": str(row.track_id)})  # fmt: skip


def manual(db: Session, user: User, *, identity_key: str, track_id: uuid.UUID,
           requirement_id: uuid.UUID | None = None) -> RecordingMatch:  # fmt: skip
    """``POST /recording-matches``: a person says this owned track is that expected recording.

    People who review matches (``metadata.edit``) or manage collections (``collections.manage``) make it verified
    for every collection and album. Anyone else does it for a requirement of a collection they can edit: that
    requirement takes the track as its chosen recording, and the match waits in ``review`` for a reviewer (it never
    changes other people's collections on its own)."""
    from sonara.services.collections import access

    if (
        keys.kind_of(identity_key) not in keys.PREFIXES
        or ":" not in identity_key
        or len(identity_key) > keys.IDENTITY_MAX
    ):
        raise ValidationFailed({"identity_key": ["an expected recording's identity key"]})
    if db.scalar(select(Track.id).where(Track.id == track_id)) is None:
        raise NotFound("Track not found.")
    reviewer = user.has_permission("metadata.edit") or user.has_permission("collections.manage")
    requirement = None
    if requirement_id is not None:
        requirement = db.get(CollectionRequirement, requirement_id)
        if requirement is None or requirement.identity_key != identity_key:
            raise NotFound("Requirement not found.")
        access.get_collection(db, user, requirement.collection_id, "edit")
    elif not reviewer:
        raise Forbidden("Choose the requirement this recording is for, or ask someone who reviews matches.",
                        details={"missing": ["metadata.edit"]})  # fmt: skip
    if not reviewer and db.scalar(select(func.count()).select_from(RecordingMatch).where(
            RecordingMatch.identity_key == identity_key, RecordingMatch.track_id == track_id,
            RecordingMatch.state == "rejected", RecordingMatch.reviewed_at.isnot(None))):  # fmt: skip
        raise Conflict("Someone already said this track isn't that recording.", details={"state": "rejected"})
    now = utcnow()
    state = "verified" if reviewer else "review"
    stmt = insert(RecordingMatch).values(
        id=uuid.uuid4(), identity_key=identity_key, track_id=track_id, state=state, confidence=1.0 if reviewer else 0.9,
        method="manual", evidence={"by": str(user.id)}, origin="user",
        reviewed_by_id=user.id if reviewer else None, reviewed_at=now if reviewer else None,
        edition_track_id=requirement.edition_track_id if requirement else None, created_at=now, updated_at=now)  # fmt: skip
    update_set: dict[str, Any] = {"state": stmt.excluded.state, "confidence": stmt.excluded.confidence,
                                  "method": "manual", "origin": "user", "updated_at": now}  # fmt: skip
    if reviewer:
        update_set |= {"reviewed_by_id": user.id, "reviewed_at": now}
    stmt = stmt.on_conflict_do_update(index_elements=[RecordingMatch.identity_key, RecordingMatch.track_id],
                                      set_=update_set,
                                      where=None if reviewer else RecordingMatch.reviewed_at.is_(None))  # fmt: skip
    db.execute(stmt)
    row = db.scalar(select(RecordingMatch).where(RecordingMatch.identity_key == identity_key,
                                                 RecordingMatch.track_id == track_id))  # fmt: skip
    assert row is not None
    db.refresh(row)
    if requirement is not None and not reviewer:
        requirement.track_id = track_id
    db.flush()
    _after_matching(db, [identity_key], [])
    if reviewer:
        _history(db, row, "requirement_matched", user)
    elif requirement is not None:
        from sonara.services.collections import events

        collection = db.get(Collection, requirement.collection_id)
        if collection is not None:
            events.emit(db, "collection.review_required", collection, {"name": collection.name, "count": 1,
                                                                        "kind": "match"})  # fmt: skip
    return row


def matches_for(db: Session, identity_keys: Iterable[str]) -> dict[str, list[Found]]:
    """Stored matches of these recordings whose track exists, best first."""
    wanted = list(dict.fromkeys(identity_keys))
    out: dict[str, list[Found]] = defaultdict(list)
    if not wanted:
        return out
    for start in range(0, len(wanted), 5000):
        rows = db.execute(select(RecordingMatch).join(Track, Track.id == RecordingMatch.track_id)
                          .where(in_values(RecordingMatch.identity_key, wanted[start : start + 5000])))  # fmt: skip
        for (row,) in rows:
            out[row.identity_key].append(Found(row.track_id, row.state, row.confidence or 0.0, row.method or "",
                                               dict(row.evidence or {}), row.reviewed_at is not None, row.origin,
                                               row.id))  # fmt: skip
    for identity in out:
        out[identity].sort(key=lambda f: (-_RANK.get(f.state, 0), -f.reviewed, -f.confidence))
    return out


__all__ = ["OWNING", "UNVERIFIED", "Expected", "Found", "best", "confirm", "find", "manual", "match_edition",
           "match_identities", "match_tracks", "matches_for", "persist", "reject", "review_page"]  # fmt: skip

_ = (Album, and_)  # re-exported names used by other modules' type hints
