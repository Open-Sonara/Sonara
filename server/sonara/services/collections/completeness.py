"""B1 (identity): completeness (§51.6, §51.13, §51.36). Independent measures (ownership, playback availability,
quality compliance, originals, alternatives, videos, cloud replication) over eligible requirements; excluded ones
leave the denominator; no eligible requirement means "not applicable", never 100 %. Owned-but-unavailable recordings
stay owned (storage outages never make anything missing). Writes the cached counts on ``collections`` and the
library-wide ``release_edition_stats``; emits ``collection.completed`` / ``collection.incomplete`` and
``album.completed`` / ``album.incomplete`` on transitions only. Restricted people get counts computed for them
(stored aggregates bypass content restrictions, trap T9).

An album is compared with the tracklist of the edition it is (``release_editions.album_id``), never with another
edition's (a deluxe edition's extra tracks don't make the standard album incomplete) and never with
``albums.total_tracks`` alone (trap T7): without a catalog tracklist the expectation is provisional, and unknown for a
multi-disc album whose tags may count tracks per disc.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    AudioFile,
    Collection,
    CollectionRequirement,
    LibraryRoot,
    MediaAssetLocation,
    ReleaseEdition,
    ReleaseEditionStats,
    ReleaseEditionTrack,
    StorageLocation,
    StorageProvider,
    Track,
    TrackRelease,
    User,
)
from sonara.services.collections import matching
from sonara.services.library.text import version_tags
from sonara.services.versions import detect

THRESHOLDS = (50, 75, 90)
MEASURES = ("ownership", "playable", "quality", "originals", "alternatives", "videos", "replication")
ISSUES = ("missing_track", "missing_disc", "missing_bonus", "wrong_number", "wrong_disc", "duplicate", "wrong_version",
          "wrong_release", "unavailable", "unverified", "quality")  # fmt: skip


# --- media facts: playable, quality, replicated (batched) --------------------------------------------------------


def playable_map(db: Session, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, bool]:
    """Whether each owned track can be played now: a present file (``Track.available``), or on servers with remote
    storage the batched availability of its primary file (``available`` or ``cached``). Ownership never depends on
    this."""
    from sonara.services.storage import media

    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return {}
    rows = db.execute(
        select(Track.id, Track.available, Track.primary_audio_file_id).where(in_values(Track.id, ids))
    ).all()
    out = {tid: bool(available) for tid, available, _ in rows}
    files = {fid: tid for tid, _, fid in rows if fid}
    if files and media.remote_enabled(db):
        states = media.availability_map(db, list(files))
        for fid, tid in files.items():
            if fid in states:
                out[tid] = states[fid] in ("available", "cached")
    return out


def replicated_map(db: Session, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, bool]:
    """Whether each track has a verified copy on cloud or other remote storage (a present, verified replica on a
    non-local provider, or its file on a remote library root). Replicas never count twice and never change
    ownership (§51.32)."""
    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return {}
    replica = (select(AudioFile.track_id).join(MediaAssetLocation, and_(MediaAssetLocation.asset_type == "audio",
                                                                        MediaAssetLocation.asset_id == AudioFile.id))
               .join(StorageLocation, StorageLocation.id == MediaAssetLocation.location_id)
               .join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
               .where(in_values(AudioFile.track_id, ids), MediaAssetLocation.state == "present",
                      MediaAssetLocation.verify_ok.is_(True), StorageProvider.kind != "local"))  # fmt: skip
    remote_root = (select(AudioFile.track_id).join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
                   .join(StorageLocation, StorageLocation.id == LibraryRoot.storage_location_id)
                   .join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
                   .where(in_values(AudioFile.track_id, ids), AudioFile.status == "present",
                          StorageProvider.kind != "local"))  # fmt: skip
    found = set(db.scalars(replica)) | set(db.scalars(remote_root))
    return {tid: tid in found for tid in ids}


def _best_files(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, AudioFile]:
    """The asset quality compliance looks at, per track: its primary file while it is present (the preferred present
    asset: ``refresh_availability`` keeps a pinned preferred asset primary), never a missing, retired or backup copy
    (QD3). Tracks without a present primary are left out (their quality is unknown, not failing). Streaming variants
    are not audio files and never count."""
    out: dict[uuid.UUID, AudioFile] = {}
    if not track_ids:
        return out
    rows = db.scalars(select(AudioFile).join(Track, Track.primary_audio_file_id == AudioFile.id)
                      .where(in_values(Track.id, track_ids), AudioFile.status == "present"))  # fmt: skip
    for row in rows:
        if row.track_id is not None:
            out[row.track_id] = row
    return out


def meets_quality(audio: AudioFile | None, constraint: dict[str, Any] | None) -> bool:
    """Whether a file meets legacy quality keys (``lossless``, ``min_bitrate_kbps``, ``min_sample_rate_hz``,
    ``min_bit_depth``, ``formats``, ``prefer_verified``): Sonara Quality's facts judged by
    ``quality.collections.legacy_evaluate`` and ``tiers.meets(…, minimum="acceptable")``. No constraint: always.
    Unknown facts are not a pass (and not a failure: Collections stores them as ``not_assessable``)."""
    from sonara.services.quality import facts, tiers
    from sonara.services.quality.collections import legacy_evaluate, legacy_rules

    rules = legacy_rules(constraint)
    if not rules:
        return True
    if audio is None:
        return False
    return tiers.meets(legacy_evaluate(facts.from_row(audio), rules), minimum="acceptable")


# --- evaluating an edition against the library -------------------------------------------------------------------


@dataclass(slots=True)
class Position:
    disc_number: int
    position: int
    title: str | None
    length_ms: int | None
    is_bonus: bool
    identity_key: str
    recording_key: str
    edition_track_id: uuid.UUID | None
    isrc: str | None = None
    musicbrainz_recording_id: str | None = None
    satisfaction: str = "missing"  # owned | owned_quality_fail | unverified | missing
    track_id: uuid.UUID | None = None
    match: matching.Found | None = None
    playable: bool | None = None
    candidate_track_id: uuid.UUID | None = None
    issues: list[str] = field(default_factory=list)
    track: dict[str, Any] | None = None

    def out(self) -> dict[str, Any]:
        return {"disc_number": self.disc_number, "position": self.position, "title": self.title,
                "length_ms": self.length_ms, "is_bonus": self.is_bonus, "identity_key": self.identity_key,
                "edition_track_id": str(self.edition_track_id) if self.edition_track_id else None,
                "isrc": self.isrc, "musicbrainz_recording_id": self.musicbrainz_recording_id,
                "satisfaction": self.satisfaction, "track_id": str(self.track_id) if self.track_id else None,
                "track": self.track, "playable": self.playable,
                "match": {"id": str(self.match.match_id) if self.match.match_id else None, "state": self.match.state,
                          "confidence": self.match.confidence, "method": self.match.method,
                          "reviewed": self.match.reviewed} if self.match else None,
                "candidate_track_id": str(self.candidate_track_id) if self.candidate_track_id else None,
                "issues": self.issues}  # fmt: skip


@dataclass(slots=True)
class Evaluation:
    edition: ReleaseEdition | None
    album: Album | None
    positions: list[Position]
    expected: int | None
    provisional: bool
    extra_tracks: list[dict[str, Any]] = field(default_factory=list)
    issues: dict[str, list[Any]] = field(default_factory=lambda: defaultdict(list))
    replicated: int = 0

    def counts(self) -> dict[str, Any]:
        owned = sum(1 for p in self.positions if p.satisfaction in ("owned", "owned_quality_fail"))
        expected = self.expected
        missing = sum(1 for p in self.positions if p.satisfaction == "missing")
        completion = round(owned * 100.0 / expected, 2) if expected else None
        return {"expected": expected, "owned": owned if expected is not None or self.positions else None,
                "missing": missing if expected is not None else None,
                "unverified": sum(1 for p in self.positions if p.satisfaction == "unverified"),
                "playable": sum(1 for p in self.positions if p.satisfaction in ("owned", "owned_quality_fail")
                                and p.playable),
                "quality_fail": sum(1 for p in self.positions if p.satisfaction == "owned_quality_fail"),
                "replicated": self.replicated, "completion": completion, "provisional": self.provisional,
                "computed": True}  # fmt: skip

    def issues_out(self) -> list[dict[str, Any]]:
        return [{"kind": kind, "count": len(items), "items": items[:200]}
                for kind in ISSUES if (items := self.issues.get(kind))]  # fmt: skip


def _track_out(track: Track) -> dict[str, Any]:
    return {"id": str(track.id), "title": track.title, "artists": [a.name for a in track.display_artists],
            "album_id": str(track.album_id) if track.album_id else None,
            "album": track.album.title if track.album else None, "disc_number": track.disc_number,
            "track_number": track.track_number, "duration_ms": track.duration_ms, "available": track.available}  # fmt: skip


def _album_tracks(db: Session, album: Album) -> list[tuple[Track, int, int]]:
    """The album's owned tracks (its own and merged appearances) with their disc and number (ORM: restrictions
    apply)."""
    own = list(db.scalars(select(Track).where(Track.album_id == album.id)))
    out = [(t, int(t.disc_number or 1), int(t.track_number or 0)) for t in own]
    seen = {t.id for t in own}
    rows = db.execute(select(Track, TrackRelease.disc_number, TrackRelease.track_number)
                      .join(TrackRelease, TrackRelease.track_id == Track.id).where(TrackRelease.album_id == album.id)).all()  # fmt: skip
    for track, disc, number in rows:
        if track.id not in seen:
            out.append((track, int(disc or 1), int(number or 0)))
    return out


def evaluate_edition(db: Session, edition: ReleaseEdition | None, album: Album | None = None, *,
                     quality: dict[str, Any] | None = None, persist: bool = False) -> Evaluation:  # fmt: skip
    """Compare an edition's tracklist (or, without one, the owned album's own expectation) with the library.
    Uses identifier joins, the album's tracks and stored matches; ``persist`` also stores the matches (background
    work only: it scores the whole library for positions of editions nobody owns)."""
    if album is None and edition is not None and edition.album_id is not None:
        album = db.get(Album, edition.album_id)
    rows = list(db.scalars(select(ReleaseEditionTrack).where(ReleaseEditionTrack.edition_id == edition.id)
                           .order_by(ReleaseEditionTrack.disc_number, ReleaseEditionTrack.position))) if edition else []  # fmt: skip
    if not rows:
        return _evaluate_provisional(db, edition, album, quality=quality)
    from sonara.services.collections import catalog

    provider_ids = matching.provider_track_ids(edition) if edition else {}
    items = [matching.expected_from_position(r, edition, provider_ids) for r in rows]  # type: ignore[arg-type]
    if album is not None:
        for item in items:
            item.context_album_id = album.id
    results = matching.find(db, items, library=persist)
    stored = matching.matches_for(db, [i.identity_key for i in items])
    if persist:
        matching.persist(db, results, items)
    positions: list[Position] = []
    for row in rows:
        merged = {f.track_id: f for f in stored.get(row.identity_key, [])}
        for f in results.get(row.identity_key, []):
            if f.track_id not in merged or not merged[f.track_id].reviewed:
                merged[f.track_id] = f
        found = sorted(merged.values(), key=lambda f: (-matching._RANK.get(f.state, 0), -f.confidence))
        decided = matching.best(found)
        position = Position(row.disc_number, row.position, row.title, row.length_ms, row.is_bonus, row.identity_key,
                            catalog.recording_key(row), row.id, row.isrc,
                            str(row.musicbrainz_recording_id) if row.musicbrainz_recording_id else None)  # fmt: skip
        if decided is not None and decided.state in matching.OWNING:
            position.satisfaction, position.track_id, position.match = "owned", decided.track_id, decided
        elif decided is not None and decided.state in matching.UNVERIFIED:
            position.satisfaction, position.match, position.candidate_track_id = (
                "unverified",
                decided,
                decided.track_id,
            )
        positions.append(position)
    return _finish(db, Evaluation(edition, album, positions, len(positions),
                                  edition is None or edition.catalog_state != "complete"), quality)  # fmt: skip


def _evaluate_provisional(db: Session, edition: ReleaseEdition | None, album: Album | None, *,
                          quality: dict[str, Any] | None) -> Evaluation:  # fmt: skip
    """Without a catalog tracklist: positions 1..N from the album's tags (``total_tracks``) on a single-disc album;
    unknown on a multi-disc one (tags may count tracks per disc, trap T7)."""
    total = (edition.track_count if edition else None) or (album.total_tracks if album else None)
    discs = (edition.disc_count if edition else None) or (album.total_discs if album else None) or 1
    owned = _album_tracks(db, album) if album is not None else []
    if not total or discs > 1 or any(d > 1 for _, d, _ in owned):
        evaluation = Evaluation(edition, album, [], None, True)
        for track, disc, number in owned:
            evaluation.extra_tracks.append(
                {**_track_out(track), "disc_number": disc, "track_number": number or None}
            )
        return evaluation
    by_number: dict[int, list[Track]] = defaultdict(list)
    for track, _, number in owned:
        by_number[number].append(track)
    positions = []
    edition_key = edition.id if edition else uuid.UUID(int=0)
    for number in range(1, int(total) + 1):
        tracks = by_number.get(number, [])
        identity = f"pos:{edition_key}:1:{number}"
        position = Position(1, number, tracks[0].title if tracks else None, tracks[0].duration_ms if tracks else None,
                            False, identity, identity, None)  # fmt: skip
        if tracks:
            position.satisfaction, position.track_id = "owned", tracks[0].id
            position.match = matching.Found(tracks[0].id, "high_confidence", 0.9, "track_number",
                                            {"from": "album tags"})  # fmt: skip
        positions.append(position)
    evaluation = Evaluation(edition, album, positions, int(total), True)
    for track, disc, number in owned:
        if not number or number > total:  # no number, or past the album's own count
            evaluation.extra_tracks.append(
                {**_track_out(track), "disc_number": disc, "track_number": number or None}
            )
    for number, tracks in by_number.items():
        if number and len(tracks) > 1 and number <= total:
            evaluation.issues["duplicate"].append({"disc_number": 1, "position": number,
                                                   "track_ids": [str(t.id) for t in tracks]})  # fmt: skip
    return _finish(db, evaluation, quality)


def _finish(db: Session, evaluation: Evaluation, quality: dict[str, Any] | None) -> Evaluation:
    """Track details, playability, quality and replication of the owned positions, and the album's issues."""
    owned_ids = [p.track_id for p in evaluation.positions if p.track_id]
    candidate_ids = [p.candidate_track_id for p in evaluation.positions if p.candidate_track_id]
    tracks = matching._load_tracks(
        db, [*owned_ids, *candidate_ids]
    )  # ORM: restricted people see their music only
    for p in evaluation.positions:
        if p.track_id and p.track_id not in tracks:
            p.satisfaction, p.track_id, p.match = "missing", None, None  # not visible to this person
        if p.candidate_track_id and p.candidate_track_id not in tracks:
            p.satisfaction, p.candidate_track_id, p.match = "missing", None, None
    owned_ids = [p.track_id for p in evaluation.positions if p.track_id]
    playable = playable_map(db, owned_ids)
    files = _best_files(db, owned_ids) if quality else {}
    replicated = replicated_map(db, owned_ids)
    evaluation.replicated = sum(1 for tid in set(owned_ids) if replicated.get(tid))
    issues = evaluation.issues
    for p in evaluation.positions:
        shown = p.track_id or p.candidate_track_id
        track = tracks.get(shown) if shown else None
        if track is not None:
            p.track = _track_out(track)
        if p.track_id:
            p.playable = playable.get(p.track_id, False)
            if quality and _below(files.get(p.track_id), quality):
                p.satisfaction = "owned_quality_fail"
                p.issues.append("quality")
                issues["quality"].append(_slot(p))
            if not p.playable:
                p.issues.append("unavailable")
                issues["unavailable"].append(_slot(p))
        if p.satisfaction == "unverified":
            p.issues.append("unverified")
            issues["unverified"].append(_slot(p))
        if p.satisfaction == "missing":
            p.issues.append("missing_bonus" if p.is_bonus else "missing_track")
            issues["missing_bonus" if p.is_bonus else "missing_track"].append(_slot(p))
    _album_issues(db, evaluation, tracks)
    return evaluation


def _below(audio: AudioFile | None, rules: dict[str, Any]) -> bool:
    """A present asset that fails legacy quality keys (unknown facts and unreachable files never fail)."""
    from sonara.services.quality import facts
    from sonara.services.quality.collections import legacy_evaluate, legacy_rules

    wanted = legacy_rules(rules)
    if audio is None or not wanted:
        return False
    return legacy_evaluate(facts.from_row(audio), wanted).compliance == "below_minimum"


def _slot(p: Position) -> dict[str, Any]:
    return {"disc_number": p.disc_number, "position": p.position, "title": p.title,
            "track_id": str(p.track_id or p.candidate_track_id) if (p.track_id or p.candidate_track_id) else None}  # fmt: skip


def _album_issues(db: Session, evaluation: Evaluation, tracks: dict[uuid.UUID, Track]) -> None:
    """Numbering, discs, duplicates, wrong versions and tracks that aren't on this edition (§51.6)."""
    album, issues = evaluation.album, evaluation.issues
    positions = evaluation.positions
    if not positions or evaluation.expected is None:
        return
    multi_disc = len({p.disc_number for p in positions}) > 1
    owned_discs = {p.disc_number for p in positions if p.track_id}
    if (
        multi_disc
        and owned_discs
        and evaluation.edition is not None
        and evaluation.edition.catalog_state != "provisional"
    ):
        for disc in sorted({p.disc_number for p in positions} - owned_discs):
            issues["missing_disc"].append({"disc_number": disc})
    if album is None:
        return
    owned = _album_tracks(db, album)
    slot_of = {(p.disc_number, p.position): p for p in positions}
    claimed: dict[uuid.UUID, list[Position]] = defaultdict(list)
    for p in positions:
        if p.track_id:
            claimed[p.track_id].append(p)
    by_track = {t.id: (disc, number) for t, disc, number in owned}
    numbers: dict[tuple[int, int], list[uuid.UUID]] = defaultdict(list)
    for track, disc, number in owned:
        if number:
            numbers[(disc, number)].append(track.id)
    for (disc, number), ids in numbers.items():
        if len(ids) > 1 and not any(i.get("position") == number and i.get("disc_number") == disc
                                    for i in issues.get("duplicate", [])):  # fmt: skip
            issues["duplicate"].append(
                {"disc_number": disc, "position": number, "track_ids": [str(i) for i in ids]}
            )
    if evaluation.edition is not None and evaluation.edition.catalog_state != "provisional":
        for p in positions:
            if not p.track_id or p.track_id not in by_track:
                continue
            disc, number = by_track[p.track_id]
            if number and number != p.position:
                p.issues.append("wrong_number")
                issues["wrong_number"].append({**_slot(p), "track_number": number})
            if multi_disc and disc != p.disc_number:
                p.issues.append("wrong_disc")
                issues["wrong_disc"].append({**_slot(p), "track_disc": disc})
        placed = {p.track_id for p in positions if p.track_id} | {
            p.candidate_track_id for p in positions if p.candidate_track_id
        }
        for track, disc, number in owned:
            if track.id in placed:
                continue
            slot = slot_of.get((disc, number))
            entry = {**_track_out(track), "disc_number": disc, "track_number": number or None}
            if slot is not None and slot.title and detect.title_key(slot.title) == detect.title_key(track.title) and (
                    set(version_tags(slot.title)) != set(version_tags(track.title)) or slot.satisfaction == "missing"):  # fmt: skip
                issues["wrong_version"].append(
                    {**_slot(slot), "track_id": str(track.id), "track_title": track.title}
                )
                slot.issues.append("wrong_version")
            else:
                issues["wrong_release"].append(entry)
            evaluation.extra_tracks.append(entry)


# --- library-wide edition statistics -----------------------------------------------------------------------------


def mark_editions_dirty(db: Session, edition_ids: Iterable[uuid.UUID]) -> None:
    """Mark editions' statistics (and their owned album's) for recomputation; creates the rows. Cheap."""
    for edition_id in dict.fromkeys(edition_ids):
        edition = db.get(ReleaseEdition, edition_id)
        if edition is None:
            continue
        row = db.scalar(select(ReleaseEditionStats).where(ReleaseEditionStats.edition_id == edition.id))
        if edition.album_id is not None:
            other = db.scalar(
                select(ReleaseEditionStats).where(ReleaseEditionStats.album_id == edition.album_id)
            )
            if other is not None and row is not None and other.id != row.id:
                db.delete(other)
                db.flush()
            elif other is not None and row is None:
                row = other
                row.edition_id = edition.id
        if row is None:
            row = ReleaseEditionStats(edition_id=edition.id)
            db.add(row)
        if row.album_id != edition.album_id:
            row.album_id = edition.album_id
        row.dirty = True
    db.flush()


def _seed(db: Session, limit: int) -> int:
    """Owned albums nobody evaluated yet get their edition (provisional from tags when there's no catalog) and a
    statistics row; editions linked to albums get rows too (after merges). Bounded."""
    from sonara.services.collections import catalog

    done = 0
    unlinked = list(db.scalars(select(Album).where(
        ~exists().where(ReleaseEdition.album_id == Album.id),
        or_(Album.musicbrainz_release_id.isnot(None), Album.total_tracks.isnot(None))).limit(limit)))  # fmt: skip
    for album in unlinked:
        if catalog.link_album(db, album) is not None:
            done += 1
    rowless = list(db.scalars(select(ReleaseEdition.id).where(
        ReleaseEdition.album_id.isnot(None),
        ~exists().where(ReleaseEditionStats.edition_id == ReleaseEdition.id)).limit(limit)))  # fmt: skip
    if rowless:
        mark_editions_dirty(db, rowless)
        done += len(rowless)
    return done


def _album_complete(stats: ReleaseEditionStats) -> bool:
    return stats.expected > 0 and stats.owned >= stats.expected


def refresh_edition_stats(db: Session, *, limit: int = 500) -> int:
    """Recompute dirty ``release_edition_stats`` rows (``dirty``), at most ``limit``; returns how many. Also seeds
    rows for owned albums not evaluated yet (bounded by ``limit``). Stores the matches it finds; emits
    ``album.completed`` / ``album.incomplete`` when an owned album's state changes (not on its first evaluation)."""
    _seed(db, limit)
    rows = list(db.scalars(select(ReleaseEditionStats).where(ReleaseEditionStats.dirty.is_(True))
                           .order_by(ReleaseEditionStats.computed_at.nulls_first()).limit(limit)
                           .with_for_update(skip_locked=True)))  # fmt: skip
    changed = 0
    moved = False
    for stats in rows:
        edition = db.get(ReleaseEdition, stats.edition_id) if stats.edition_id else None
        album = db.get(Album, stats.album_id) if stats.album_id else None
        if edition is None and album is not None:
            from sonara.services.collections import catalog

            edition = catalog.link_album(db, album)
        if edition is None and album is None:
            db.delete(stats)
            continue
        before = (stats.computed_at is not None, _album_complete(stats), stats.expected, stats.owned)
        evaluation = evaluate_edition(db, edition, album, persist=True)
        counts = evaluation.counts()
        stats.expected = min(int(counts["expected"] or 0), 32767)
        stats.owned = min(int(counts["owned"] or 0), 32767)
        stats.missing = min(int(counts["missing"] or 0), 32767)
        stats.unverified = min(int(counts["unverified"]), 32767)
        stats.quality_fail = min(int(counts["quality_fail"]), 32767)
        stats.playable = min(int(counts["playable"]), 32767)
        stats.replicated = min(int(counts["replicated"]), 32767)
        stats.provisional = bool(counts["provisional"])
        stats.dirty, stats.computed_at = False, utcnow()
        changed += 1
        if before[0] and album is not None and stats.expected > 0 and before[1] != _album_complete(stats):
            _album_event(db, album, edition, stats)
        moved = moved or before[2:] != (stats.expected, stats.owned)
    if moved:
        from sonara.services.discovery import smart

        smart.mark_dirty(db)  # album completeness fields of smart playlists
    db.flush()
    return changed


def _album_event(
    db: Session, album: Album, edition: ReleaseEdition | None, stats: ReleaseEditionStats
) -> None:
    from sonara.services import hooks

    complete = _album_complete(stats)
    payload = {"album_id": str(album.id), "title": album.title, "artist_id": str(album.album_artist_id),
               "expected": int(stats.expected), "owned": int(stats.owned),
               "edition_id": str(edition.id) if edition else None, "provisional": bool(stats.provisional)}  # fmt: skip
    if not complete:
        payload["missing"] = int(stats.missing)
    hooks.emit(db, "album.completed" if complete else "album.incomplete", payload)


def edition_counts(db: Session, edition: ReleaseEdition | None, album: Album | None) -> dict[str, Any]:
    """Counts computed for the person asking (their content restrictions apply), instead of the stored ones."""
    return evaluate_edition(db, edition, album).counts()


# --- albums -------------------------------------------------------------------------------------------------------


def _album_edition(db: Session, album_id: uuid.UUID) -> tuple[Album, ReleaseEdition | None]:
    album = db.get(Album, album_id)  # ORM: restricted people only reach albums they may see
    if album is None or db.scalar(select(Album.id).where(Album.id == album_id)) is None:
        raise NotFound("Album not found.")
    edition = db.scalar(select(ReleaseEdition).where(ReleaseEdition.album_id == album.id))
    return album, edition


def album_completeness(db: Session, user: User, album_id: uuid.UUID) -> dict[str, Any]:
    """``GET /albums/{id}/completeness``: the owned album against its edition's tracklist: ``{edition, expected,
    owned, missing, completion, provisional, issues: [missing_track, missing_disc, missing_bonus, wrong_number,
    wrong_disc, duplicate, wrong_version, wrong_release, unavailable, unverified, quality]}``. Also ``tracks`` (every
    position with its state), ``extra_tracks`` (owned tracks that aren't on the edition), ``can_fetch`` (a
    provider knows the edition: a refresh can fetch its tracklist) and ``computed_at`` of the stored statistics."""
    from sonara.services.collections import catalog

    album, edition = _album_edition(db, album_id)
    evaluation = evaluate_edition(db, edition, album)
    counts = evaluation.counts()
    if counts["expected"] is None:
        counts["owned"] = len(evaluation.extra_tracks)  # what the album has, with nothing to compare it with
    stats = db.scalar(select(ReleaseEditionStats).where(ReleaseEditionStats.album_id == album.id))
    can_fetch = bool(album.musicbrainz_release_id) or bool(edition and (
        edition.musicbrainz_release_id or any(k != "library" for k in (edition.provenance or {}))))  # fmt: skip
    return {
        "album_id": str(album.id), "title": album.title,
        "edition": catalog._edition_out(db, edition) if edition else None,
        **counts, "catalog_state": edition.catalog_state if edition else "provisional",
        "issues": evaluation.issues_out(), "tracks": [p.out() for p in evaluation.positions],
        "extra_tracks": evaluation.extra_tracks, "can_fetch": can_fetch,
        "computed_at": stats.computed_at.isoformat() if stats and stats.computed_at else None,
    }  # fmt: skip


def album_missing(db: Session, user: User, album_id: uuid.UUID) -> list[dict[str, Any]]:
    """``GET /albums/{id}/missing``: the positions of the album's edition that no owned recording satisfies
    (``unverified`` ones have a candidate waiting for review and are listed with it)."""
    album, edition = _album_edition(db, album_id)
    evaluation = evaluate_edition(db, edition, album)
    return [p.out() for p in evaluation.positions if p.satisfaction in ("missing", "unverified")]


# --- collections --------------------------------------------------------------------------------------------------


def _role(req_constraint: dict[str, Any]) -> str | None:
    role = req_constraint.get("role") if isinstance(req_constraint, dict) else None
    return role if role in ("original", "alternative") else None


def _measure(eligible: int, satisfied: int) -> dict[str, Any]:
    return {"eligible": eligible, "satisfied": satisfied,
            "percent": round(satisfied * 100.0 / eligible, 2) if eligible > 0 else None}  # fmt: skip


def _count(db: Session, collection: Collection, *, visible_only: bool) -> dict[str, Any]:
    """Every measure of a collection, from its requirements. ``visible_only``: owned only through tracks the person
    may see (ORM loader criteria)."""
    reqs = list(db.execute(select(CollectionRequirement.id, CollectionRequirement.kind, CollectionRequirement.state,
                                  CollectionRequirement.satisfaction, CollectionRequirement.satisfied_track_id,
                                  CollectionRequirement.playable, CollectionRequirement.replicated,
                                  CollectionRequirement.version_constraint, CollectionRequirement.edition_id,
                                  CollectionRequirement.quality_state)
                           .where(CollectionRequirement.collection_id == collection.id)).all())  # fmt: skip
    visible: set[uuid.UUID] | None = None
    if visible_only:
        ids = [r.satisfied_track_id for r in reqs if r.satisfied_track_id]
        visible = set(db.scalars(select(Track.id).where(in_values(Track.id, ids)))) if ids else set()
    video_kind = collection.kind == "video_set"
    c: dict[str, int] = defaultdict(int)
    for r in reqs:
        if r.state != "eligible":
            c["excluded"] += 1
            continue
        satisfaction = r.satisfaction
        if visible is not None and r.satisfied_track_id and r.satisfied_track_id not in visible:
            satisfaction = "missing"
        owned = satisfaction in ("owned", "owned_quality_fail")
        if r.kind == "video" and not video_kind:
            c["videos"] += 1
            c["videos_ok"] += int(owned)
            continue
        c["eligible"] += 1
        c["owned"] += int(owned)
        if owned:
            quality = r.quality_state or "not_assessable"
            c[f"quality_{quality}"] += 1
            c["quality_applicable"] += int(quality != "not_applicable")
        c["unverified"] += int(satisfaction == "unverified")
        c["missing"] += int(satisfaction == "missing")
        c["playable"] += int(owned and bool(r.playable))
        c["replicated"] += int(owned and bool(r.replicated))
        role = _role(r.version_constraint)
        if role:
            c[f"{role}s"] += 1
            c[f"{role}s_ok"] += int(owned)
        if video_kind:
            c["videos"] += 1
            c["videos_ok"] += int(owned)
    c["quality_ok"] = c.get("quality_preferred", 0)  # preferred quality compliance (§52.29)
    c["quality_fail"] = c.get("quality_below_quality", 0)
    editions = {r.edition_id for r in reqs if r.edition_id}
    provisional = bool((collection.stats or {}).get("catalog_incomplete"))
    if editions and not provisional:
        provisional = bool(db.scalar(select(func.count()).select_from(ReleaseEdition).where(
            in_values(ReleaseEdition.id, list(editions)), ReleaseEdition.catalog_state != "complete")))  # fmt: skip
    c["provisional"] = int(provisional)
    return dict(c)


def recompute(db: Session, collection: Collection, *, silent: bool = False) -> dict[str, Any]:
    """Recount a collection's requirements into its cached statistics and emit transition events. ``silent``: no
    threshold or completion events (the first count with Sonara Quality's states is always silent, QD9: the quality
    measure changed meaning, from "meets the profile's keys among eligible" to "preferred among owned")."""
    from sonara.services.quality import collections as quality_collections

    c = _count(db, collection, visible_only=False)
    eligible, owned = c.get("eligible", 0), c.get("owned", 0)
    satisfied = (
        owned  # ownership and quality are separate (§52.29): quality never makes a recording unsatisfied
    )
    extra = dict(collection.stats or {})
    silent = silent or extra.get("quality_semantics") != quality_collections.SEMANTICS
    previous_computed = collection.stats_at is not None and not silent
    was_complete = collection.eligible_count > 0 and collection.satisfied_count >= collection.eligible_count
    before = {m: _percent_of(collection, m) for m in ("ownership", "playable", "quality")}
    old = (collection.eligible_count, collection.satisfied_count, collection.owned_count, collection.playable_count,
           collection.quality_ok_count, collection.replicated_count, collection.unverified_count,
           collection.missing_count, collection.excluded_count, collection.provisional)  # fmt: skip
    collection.eligible_count, collection.satisfied_count, collection.owned_count = eligible, satisfied, owned
    collection.playable_count, collection.quality_ok_count = c.get("playable", 0), c.get("quality_ok", 0)
    collection.replicated_count, collection.unverified_count = c.get("replicated", 0), c.get("unverified", 0)
    collection.missing_count, collection.excluded_count = c.get("missing", 0), c.get("excluded", 0)
    collection.provisional = bool(c.get("provisional"))
    extra.pop("quality_strict", None)
    extra.update({"quality_fail": c.get("quality_fail", 0), "originals": c.get("originals", 0),
                  "originals_ok": c.get("originals_ok", 0), "alternatives": c.get("alternatives", 0),
                  "alternatives_ok": c.get("alternatives_ok", 0), "videos": c.get("videos", 0),
                  "videos_ok": c.get("videos_ok", 0), "quality": _coverage(c),
                  "quality_profile": quality_collections.describe(db, collection),
                  "quality_semantics": quality_collections.SEMANTICS})  # fmt: skip
    collection.stats = extra
    collection.stats_at = utcnow()
    db.flush()
    now_complete = eligible > 0 and satisfied >= eligible
    if previous_computed and eligible > 0 and now_complete != was_complete:
        _transition(db, collection, now_complete)
    if previous_computed:
        for measure, value in before.items():
            after = _percent_of(collection, measure)
            for threshold in THRESHOLDS:
                if value is not None and after is not None and value < threshold <= after:
                    from sonara.services.collections import events

                    events.emit(db, "collection.threshold_reached", collection, {
                        "name": collection.name, "measure": measure, "value": after, "threshold": threshold})  # fmt: skip
    new = (collection.eligible_count, collection.satisfied_count, collection.owned_count, collection.playable_count,
           collection.quality_ok_count, collection.replicated_count, collection.unverified_count,
           collection.missing_count, collection.excluded_count, collection.provisional)  # fmt: skip
    if new != old:
        from sonara.services.collections import events
        from sonara.services.discovery import smart

        events.publish(db, collection, "collection.updated", {"change": "stats"})
        smart.mark_dirty(db)
    return _statistics_out(collection, c)


def _coverage(c: dict[str, Any]) -> dict[str, int]:
    """Quality coverage of the owned recordings, each state separately (§52.29: acceptable and temporary fallback
    coverage are reported on their own, never folded into compliance). ``applicable``: owned recordings a quality
    profile judges (the denominator of the quality measure)."""
    return {"applicable": c.get("quality_applicable", 0), "preferred": c.get("quality_preferred", 0),
            "acceptable": c.get("quality_acceptable", 0), "temporary": c.get("quality_temporary", 0),
            "below_quality": c.get("quality_below_quality", 0), "not_assessable": c.get("quality_not_assessable", 0),
            "not_applicable": c.get("quality_not_applicable", 0)}  # fmt: skip


def _percent_of(collection: Collection, measure: str) -> float | None:
    if measure == "quality":
        coverage = (collection.stats or {}).get("quality")
        applicable = int(coverage.get("applicable") or 0) if isinstance(coverage, dict) else 0
        if applicable <= 0 or (collection.stats or {}).get("quality_semantics") is None:
            return None
        return round(collection.quality_ok_count * 100.0 / applicable, 2)
    if collection.eligible_count <= 0:
        return None
    value = {"ownership": collection.owned_count, "playable": collection.playable_count}[measure]
    return round(value * 100.0 / collection.eligible_count, 2)


def _transition(db: Session, collection: Collection, complete: bool) -> None:
    from sonara.services.collections import events, history

    payload: dict[str, Any] = {"name": collection.name, "kind": collection.kind,
                               "eligible": collection.eligible_count, "satisfied": collection.satisfied_count}  # fmt: skip
    if complete:
        events.emit(db, "collection.completed", collection, payload)
        history.record(db, collection, "completed", verified=not collection.provisional,
                       details={"eligible": collection.eligible_count, "satisfied": collection.satisfied_count})  # fmt: skip
    else:
        missing = collection.eligible_count - collection.satisfied_count
        events.emit(db, "collection.incomplete", collection, {**payload, "missing": missing})
        history.record(db, collection, "incomplete", details={"eligible": collection.eligible_count,
                                                              "satisfied": collection.satisfied_count})  # fmt: skip


def _statistics_out(collection: Collection, c: dict[str, Any]) -> dict[str, Any]:
    eligible = c.get("eligible", 0)
    coverage = _coverage(c)
    return {
        "ownership": _measure(eligible, c.get("owned", 0)),
        "satisfied": _measure(eligible, c.get("owned", 0)),
        "playable": _measure(eligible, c.get("playable", 0)),
        "quality": _measure(coverage["applicable"], coverage["preferred"]),
        "quality_coverage": coverage,
        "originals": _measure(c.get("originals", 0), c.get("originals_ok", 0)),
        "alternatives": _measure(c.get("alternatives", 0), c.get("alternatives_ok", 0)),
        "videos": _measure(c.get("videos", 0), c.get("videos_ok", 0)),
        "replication": _measure(eligible, c.get("replicated", 0)),
        "unverified": c.get("unverified", 0), "missing": c.get("missing", 0), "excluded": c.get("excluded", 0),
        "quality_fail": c.get("quality_fail", 0),
        "provisional": bool(c.get("provisional")),
        "computed_at": collection.stats_at.isoformat() if collection.stats_at else None,
    }  # fmt: skip


def statistics(db: Session, user: User, collection: Collection) -> dict[str, Any]:
    """``GET /collections/{id}/statistics``: ``{ownership, playable, quality, originals, alternatives, videos,
    replication}``, each ``{eligible, satisfied, percent (null: not applicable)}``, plus ``quality_coverage``,
    ``quality_profile``, ``provisional``, ``estimated_bytes`` (labelled estimated) and ``computed_at``. Restricted
    people get counts of the music they may see, computed now (trap T9)."""
    from sonara.services.collections import catalog
    from sonara.services.quality import collections as quality_collections

    restricted = catalog._restricted(db)
    c = _count(db, collection, visible_only=restricted)
    out = _statistics_out(collection, c)
    out["quality_profile"] = quality_collections.describe(db, collection)
    owned_bytes, average = _sizes(db, collection)
    out["storage"] = {"owned_bytes": owned_bytes,
                      "estimated_missing_bytes": int(average * c.get("missing", 0)) if average else None,
                      "estimated": True}  # fmt: skip
    out["estimated_bytes"] = owned_bytes + (int(average * c.get("missing", 0)) if average else 0)
    out["estimated"] = True
    out["restricted"] = restricted
    return out


def _sizes(db: Session, collection: Collection) -> tuple[int, float | None]:
    """The size of the collection's owned recordings (each recording's best file once, however many collections or
    replicas it has) and the average, for an estimate of what's missing."""
    best = (select(AudioFile.track_id, func.max(AudioFile.size_bytes).label("size"))
            .where(AudioFile.track_id.in_(select(CollectionRequirement.satisfied_track_id).where(
                CollectionRequirement.collection_id == collection.id,
                CollectionRequirement.satisfied_track_id.isnot(None))))
            .group_by(AudioFile.track_id).subquery())  # fmt: skip
    total, average = db.execute(select(func.coalesce(func.sum(best.c.size), 0), func.avg(best.c.size))).one()
    return int(total or 0), (float(average) if average is not None else None)


# --- the albums list (Collections → Albums) ----------------------------------------------------------------------


def album_totals(db: Session) -> dict[str, int]:
    """How many owned albums are ``complete``, ``incomplete``, ``unknown`` (nothing says how many tracks they have) and
    ``pending`` (not checked yet). They are the whole library's: never show them to a restricted person."""
    expected, owned = ReleaseEditionStats.expected, ReleaseEditionStats.owned
    complete, incomplete, unknown = db.execute(select(
        func.count().filter(expected > 0, owned >= expected),
        func.count().filter(expected > 0, owned < expected),
        func.count().filter(expected == 0)).where(
        ReleaseEditionStats.album_id.isnot(None), ReleaseEditionStats.computed_at.isnot(None))).one()  # fmt: skip
    pending = db.scalar(select(func.count()).select_from(Album).where(
        or_(Album.musicbrainz_release_id.isnot(None), Album.total_tracks.isnot(None)),
        ~exists().where(ReleaseEditionStats.album_id == Album.id, ReleaseEditionStats.computed_at.isnot(None))))  # fmt: skip
    return {
        "complete": int(complete),
        "incomplete": int(incomplete),
        "unknown": int(unknown),
        "pending": int(pending or 0),
    }


def album_list(db: Session, user: User, *, state: str = "incomplete", q: str | None = None, sort: str = "completion",
               limit: int = 50, cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    """``GET /library/album-completeness``: owned albums with their stored completeness. ``state``: ``complete``,
    ``incomplete``, ``unknown`` (no expectation: a multi-disc album without a catalog tracklist) or ``all``;
    ``sort``: ``completion`` (closest to complete first) or ``title``. Restricted people only see albums they may
    see, with counts computed for them. ``pending``: owned albums not evaluated yet (the "Check all albums" job
    evaluates them)."""
    from sonara.core.errors import BadRequest, ValidationFailed
    from sonara.core.pagination import decode_cursor, encode_cursor
    from sonara.models import Artist
    from sonara.services.collections import catalog

    if state not in ("complete", "incomplete", "unknown", "all"):
        raise ValidationFailed({"state": ["complete, incomplete, unknown or all"]})
    if sort not in ("completion", "title"):
        raise ValidationFailed({"sort": ["completion or title"]})
    ratio = ReleaseEditionStats.owned * 1.0 / func.nullif(ReleaseEditionStats.expected, 0)
    stmt = (select(Album, ReleaseEditionStats).join(ReleaseEditionStats, ReleaseEditionStats.album_id == Album.id)
            .where(ReleaseEditionStats.computed_at.isnot(None)))  # fmt: skip
    if state == "complete":
        stmt = stmt.where(
            ReleaseEditionStats.expected > 0, ReleaseEditionStats.owned >= ReleaseEditionStats.expected
        )
    elif state == "incomplete":
        stmt = stmt.where(
            ReleaseEditionStats.expected > 0, ReleaseEditionStats.owned < ReleaseEditionStats.expected
        )
    elif state == "unknown":
        stmt = stmt.where(ReleaseEditionStats.expected == 0)
    if q and q.strip():
        needle = q.strip().replace("\\", "").replace("%", "").replace("_", " ")[:100]
        stmt = stmt.where(or_(Album.title.ilike(f"%{needle}%"), Album.album_artist_id.in_(
            select(Artist.id).where(Artist.name.ilike(f"%{needle}%")))))  # fmt: skip
    if sort == "completion":
        value = func.coalesce(ratio, -1.0)
        stmt = stmt.order_by(value.desc(), Album.id)
        if cursor:
            last, ident = decode_cursor(cursor, 2)
            try:
                stmt = stmt.where(
                    or_(value < float(last), and_(value == float(last), Album.id > uuid.UUID(str(ident))))
                )
            except (TypeError, ValueError) as exc:
                raise BadRequest("Invalid cursor.") from exc
    else:
        stmt = stmt.order_by(Album.title_normalized, Album.id)
        if cursor:
            last, ident = decode_cursor(cursor, 2)
            try:
                stmt = stmt.where(or_(Album.title_normalized > str(last), and_(Album.title_normalized == str(last),
                                                                               Album.id > uuid.UUID(str(ident)))))  # fmt: skip
            except ValueError as exc:
                raise BadRequest("Invalid cursor.") from exc
    rows = db.execute(stmt.limit(limit + 1)).all()
    nxt = None
    if len(rows) > limit:
        album, stats = rows[limit - 1]
        key = (
            (stats.owned / stats.expected if stats.expected else -1.0)
            if sort == "completion"
            else album.title_normalized
        )
        nxt = encode_cursor([key, str(album.id)])
    restricted = catalog._restricted(db)
    items = []
    for album, stats in rows[:limit]:
        edition = db.get(ReleaseEdition, stats.edition_id) if stats.edition_id else None
        counts = edition_counts(db, edition, album) if restricted else catalog._stats_out(stats)
        items.append({"album_id": str(album.id), "title": album.title,
                      "artist": {"id": str(album.album_artist_id), "name": album.album_artist.name if album.album_artist else None},
                      "artwork_url": catalog._album_art(album), "year": album.original_year or album.release_year,
                      "edition_id": str(edition.id) if edition else None,
                      "edition_label": edition.edition_label if edition else None,
                      "catalog_state": edition.catalog_state if edition else "provisional", **counts,
                      "computed_at": stats.computed_at.isoformat() if stats.computed_at else None})  # fmt: skip
    totals = album_totals(db)
    pending = totals.pop("pending")
    return {"items": items, "next_cursor": nxt, "pending": pending, "restricted": restricted,
            "totals": None if restricted else totals}  # fmt: skip
