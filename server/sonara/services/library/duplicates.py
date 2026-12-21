"""Duplicate detection and resolution, in four tiers.

1. ``exact``: the files have identical contents (same SHA-256 checksum).
2. ``identical``: the same recording by fingerprint (similarity ≥ 0.95) despite different names, codecs or bitrates.
3. ``same_recording`` (the same ISRC or MusicBrainz recording id, or fingerprints that match ≥ 0.85) and
   ``possible`` (same title, primary artist, version and duration but no fingerprint to confirm).
4. ``related``: other versions of the same song (live, remix, edits, remasters, fingerprints that differ). These
   are not duplicates; they are listed separately and can only be dismissed, never merged.

Versions come from title markers and from the recording's version types (Phase 18): two recordings with different
version types (a remaster and the original, a clean and an explicit edit, a nightcore edit) are never duplicates,
even when their fingerprints match closely, so they can never be merged automatically. Only identical files and
verified copies of the same recording are.

Each group also gets a class (Phase 33, §48.8), the finer distinction a person sees: ``identical_files`` (tier 1),
``re_encode`` (the same recording at the same quality, maybe in another codec), ``quality_variant`` (the same
recording at a different quality: lossless and lossy, a much lower bitrate, another sample rate or bit depth),
``similar_metadata`` (metadata only), and for related recordings ``mastering`` (fingerprints or identifiers say the
same recording, but the local analysis measures a different loudness, loudness range or peak, so it is another
mastering: related, never merged automatically), ``modified_performance`` (a nightcore, sped up, remix or edit of
it), ``independent_performance`` (a live, cover or acoustic performance), ``other_version`` and
``different_recording`` (the same title and artist, another recording).

Resolving a group either keeps both (the pairs are remembered and not flagged again) or merges the tracks:
one track stays, the others' files become additional files of it, and playlists, favorites, ratings, play
statistics and history move to it, as do version types, credits and recording relationships
(:mod:`sonara.services.versions.merging`). Automatic merges skip groups whose recordings have different confirmed
version types or confirmed links to different songs; a person merging them sees why first. Files are never deleted; on request (and for automatic merges with
``move_files``), the other files in writable libraries move to the backup folder, which nothing scans, and each
can be put back (:func:`restore`); read-only libraries are left alone. The ``duplicates`` settings can resolve
tier 1 and tier 2 groups automatically when their confidence is high enough; nothing else is ever automatic.
"""

from __future__ import annotations

import hashlib
import itertools
import logging
import os
import shutil
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from sqlalchemy import and_, case, delete, func, null, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, NotFound, PathNotAllowed, ProtectionBlocked, ValidationFailed
from sonara.core.paths import paths_overlap, resolve_within_bases, safe_join, sanitize_component
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    AudioAnalysisResult,
    AudioFeatures,
    AudioFile,
    AudioFingerprint,
    DuplicateBackup,
    DuplicateGroup,
    DuplicateIgnore,
    DuplicateMember,
    LibraryRoot,
    MetadataLock,
    RecordingVersionType,
    Track,
    TrackArtist,
    User,
)
from sonara.services.analysis import fingerprint as fp
from sonara.services.library.catalog import refresh_availability
from sonara.services.library.text import fold
from sonara.services.matching import core_title
from sonara.services.storage.base import StorageError

if TYPE_CHECKING:
    from sonara.services.settings import DuplicateSettings

logger = logging.getLogger(__name__)
SAME_RECORDING = 0.85
IDENTICAL = 0.95
DURATION_WINDOW_S = 3.0
TIERS = {"exact": 1, "identical": 2, "same_recording": 3, "possible": 3, "related": 4}
# Another mastering, by the local analysis: integrated loudness (LU), loudness range (LU), or the peak (dB) with some
# loudness change too. A plain re-encode moves loudness by a few hundredths of a LU and the peak by about a dB.
MASTERING_LOUDNESS_LU = 1.5
MASTERING_RANGE_LU = 2.0
MASTERING_PEAK_DB = 2.0
# A lossy copy at this bitrate ratio or more is a quality variant rather than a re-encode at the same quality.
QUALITY_BITRATE_RATIO = 1.25
DUPLICATE_CLASSES = ("identical_files", "re_encode", "quality_variant", "mastering", "modified_performance",
                     "independent_performance", "other_version", "different_recording", "similar_metadata")  # fmt: skip
AUTOMATIC = ("keep_both", "keep_best", "keep_original", "keep_smallest", "prefer_lossless", "quarantine")


@dataclass(slots=True)
class _Info:
    id: uuid.UUID
    isrc: str | None
    mbid: str | None
    title_key: str
    artist_key: str
    versions: tuple[str, ...]
    duration_s: float | None
    size: int | None
    lossless: bool
    bitrate: int
    sample_rate: int
    bit_depth: int
    fingerprint: np.ndarray | None = None
    content_hash: bytes | None = None
    added: float = 0.0
    codec: str = ""
    loudness: float | None = None  # integrated loudness (LUFS), from the local analysis
    loudness_range: float | None = None
    peak: float | None = None
    audio_file_id: uuid.UUID | None = None  # the primary file
    # Phase 36: signs of a lossy source in a lossless file (Sonara Quality's analysis, or a manager's verdict):
    # 2 likely, 1 possible (a heuristic, never proof), 0 none known
    suspect: int = 0
    profile_id: uuid.UUID | None = None  # the recording's effective quality profile, when ranked under one
    profile_key: tuple[object, ...] | None = None


@dataclass(slots=True)
class _Pair:
    reasons: set[str] = field(default_factory=set)
    similarity: float | None = None
    identical: bool = False
    exact: bool = False


def _quality(info: _Info) -> tuple[int, int, int, int, int, int]:
    """Higher is better. A lossless file likely made from a lossy source doesn't count as lossless, and a copy with
    signs of a lossy source comes after one without (QD24); a "possible" verdict is only a tie-break."""
    return (int(info.lossless and info.suspect < 2), -info.suspect, info.bit_depth, info.sample_rate, info.bitrate,
            info.size or 0)  # fmt: skip


def _annotate(db: Session, infos: list[_Info]) -> None:
    """Rank each copy under its recording's effective quality profile when one applies (Sonara Quality's evaluator,
    the one ranking; QM30). Without quality profiles this costs one indexed lookup and changes nothing."""
    from sonara.services.quality import facts as quality_facts
    from sonara.services.quality import profiles, tiers

    if not infos:
        return
    effective = profiles.effective(db, [i.id for i in infos])
    governed = [i for i in infos if effective[i.id].profile_id is not None and i.audio_file_id is not None]
    if not governed:
        return
    known = quality_facts.for_files(db, [i.audio_file_id for i in governed if i.audio_file_id is not None])
    for info in governed:
        facts = known.get(info.audio_file_id) if info.audio_file_id is not None else None
        if facts is None:
            continue
        profile = effective[info.id]
        info.profile_id = profile.profile_id
        info.profile_key = tiers.sort_key(tiers.evaluate(facts, profile), facts)


def _pick(infos: list[_Info]) -> _Info:
    """The best copy: by the shared quality profile when every copy has the same one, else by :func:`_quality`."""
    profile_ids = {i.profile_id for i in infos}
    if len(profile_ids) == 1 and None not in profile_ids and all(i.profile_key is not None for i in infos):
        return min(infos, key=lambda i: i.profile_key or ())
    return max(infos, key=_quality)


def _load(db: Session, track_ids: list[uuid.UUID] | None = None, *, fingerprints: bool = True) -> list[_Info]:
    """What detection compares, for every available track or only ``track_ids``. Without ``fingerprints`` (choosing
    which copy to keep only needs their quality) the fingerprints aren't read or unpacked."""
    primary_artist = (
        select(Artist.name_normalized)
        .join(TrackArtist, TrackArtist.artist_id == Artist.id)
        .where(TrackArtist.track_id == Track.id, TrackArtist.role == "primary")
        .order_by(TrackArtist.position)
        .limit(1)
        .scalar_subquery()
    )
    fp_columns = (AudioFingerprint.fingerprint, AudioFingerprint.status) if fingerprints else (null(), null())
    # the effective authenticity verdict: a manager's override, else a successful analysis's
    verdict = func.coalesce(AudioAnalysisResult.authenticity_override,
                            case((AudioAnalysisResult.status == "ok", AudioAnalysisResult.authenticity)))  # fmt: skip
    query = (
        select(Track.id, Track.isrc, Track.musicbrainz_recording_id, Track.title, primary_artist, Track.version_tags,
               Track.duration_ms, AudioFile.size_bytes, AudioFile.lossless, AudioFile.bitrate_kbps,
               AudioFile.sample_rate_hz, AudioFile.bit_depth, *fp_columns, AudioFile.content_hash, Track.added_at,
               AudioFile.codec, AudioFeatures.loudness_lufs, AudioFeatures.loudness_range_lu, AudioFeatures.peak_dbfs,
               AudioFile.id, verdict)
        .join(AudioFile, AudioFile.id == Track.primary_audio_file_id)
        .outerjoin(AudioFeatures, and_(AudioFeatures.audio_file_id == AudioFile.id, AudioFeatures.status == "ok"))
        .outerjoin(AudioAnalysisResult, AudioAnalysisResult.audio_file_id == AudioFile.id)
        .where(Track.available.is_(True))
    )  # fmt: skip
    if fingerprints:
        query = query.outerjoin(AudioFingerprint, AudioFingerprint.audio_file_id == AudioFile.id)
    if track_ids is not None:
        if not track_ids:
            return []
        query = query.where(Track.id.in_(track_ids))
    rows = db.execute(query).all()
    from sonara.services.versions.service import active_types

    assigned = active_types(db, [r[0] for r in rows])
    out = []
    for (track_id, isrc, mbid, title, artist, versions, duration_ms, size, lossless, bitrate, rate, depth,
         raw, fp_status, content_hash, added_at, codec, loudness, loudness_range, peak, file_id, authenticity) in rows:  # fmt: skip
        versions = canonical_versions(versions or [], assigned.get(track_id, []))
        out.append(
            _Info(
                id=track_id, isrc=isrc, mbid=str(mbid) if mbid else None, title_key=fold(core_title(title)),
                artist_key=artist or "", versions=versions,
                duration_s=duration_ms / 1000 if duration_ms else None, size=size, lossless=bool(lossless),
                bitrate=bitrate or 0, sample_rate=rate or 0, bit_depth=depth or 0,
                fingerprint=fp.unpack(raw) if raw and fp_status == "ok" else None,
                content_hash=content_hash, added=added_at.timestamp() if added_at else 0.0, codec=codec or "",
                loudness=loudness, loudness_range=loudness_range, peak=peak, audio_file_id=file_id,
                suspect=_SUSPECT.get(authenticity or "", 0) if lossless else 0,
            )
        )  # fmt: skip
    return out


_SUSPECT = {"likely_lossy_origin": 2, "possible_lossy_origin": 1}
_TAG_TO_TYPE = {"remaster": "remastered", "extended": "extended_mix"}


def canonical_versions(tags: list[str], types: list[str]) -> tuple[str, ...]:
    """One vocabulary for title markers and version types ("original" is no version)."""
    found = {_TAG_TO_TYPE.get(t, t) for t in tags} | set(types)
    found.discard("original")
    return tuple(sorted(found))


def _key(a: uuid.UUID, b: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    return (a, b) if str(a) < str(b) else (b, a)


def find_pairs(
    infos: list[_Info], ignored: set[tuple[uuid.UUID, uuid.UUID]]
) -> dict[tuple[uuid.UUID, uuid.UUID], _Pair]:
    pairs: dict[tuple[uuid.UUID, uuid.UUID], _Pair] = defaultdict(_Pair)
    by_id = {i.id: i for i in infos}

    def close_in_time(a: _Info, b: _Info) -> bool:
        return (
            a.duration_s is None
            or b.duration_s is None
            or abs(a.duration_s - b.duration_s) <= DURATION_WINDOW_S
        )

    by_hash: dict[bytes, list[uuid.UUID]] = defaultdict(list)
    for info in infos:
        if info.content_hash:
            by_hash[info.content_hash].append(info.id)
    for ids in by_hash.values():
        for first_id, second_id in itertools.combinations(ids, 2):
            pair = pairs[_key(first_id, second_id)]
            pair.reasons.add("checksum")
            pair.similarity, pair.identical, pair.exact = 1.0, True, True

    for attr, reason in (("isrc", "isrc"), ("mbid", "musicbrainz")):
        groups: dict[str, list[uuid.UUID]] = defaultdict(list)
        for info in infos:
            value = getattr(info, attr)
            if value:
                groups[value.upper()].append(info.id)
        for ids in groups.values():
            for first_id, second_id in itertools.combinations(ids, 2):
                first, second = by_id[first_id], by_id[second_id]
                if first.versions == second.versions and close_in_time(first, second):
                    pairs[_key(first_id, second_id)].reasons.add(reason)

    with_fp = sorted(
        (i for i in infos if i.fingerprint is not None and i.duration_s), key=lambda i: i.duration_s or 0
    )
    for index, a in enumerate(with_fp):
        for b in with_fp[index + 1 :]:
            if (b.duration_s or 0) - (a.duration_s or 0) > DURATION_WINDOW_S:
                break
            assert a.fingerprint is not None
            assert b.fingerprint is not None
            if fp.quick_similarity(a.fingerprint, b.fingerprint) < SAME_RECORDING - 0.1:
                continue
            key = _key(a.id, b.id)
            if key in pairs and pairs[key].exact:
                continue
            if a.versions != b.versions:
                continue  # different versions (remaster, clean edit, …) are never duplicates, however alike
            score, _ = fp.similarity(a.fingerprint, b.fingerprint)
            if score >= SAME_RECORDING:
                pair = pairs[key]
                pair.reasons.add("fingerprint")
                pair.similarity = score
                pair.identical = score >= IDENTICAL
            elif key in pairs and pairs[key].reasons:
                pairs[
                    key
                ].similarity = score  # identifiers agree but the audio differs: keep, with the evidence

    by_song: dict[tuple[str, str, tuple[str, ...]], list[_Info]] = defaultdict(list)
    for info in infos:
        if info.title_key and info.artist_key:
            by_song[(info.title_key, info.artist_key, info.versions)].append(info)
    for members in by_song.values():
        for x, y in itertools.combinations(members, 2):
            key = _key(x.id, y.id)
            if key in pairs or x.duration_s is None or y.duration_s is None:
                continue
            if abs(x.duration_s - y.duration_s) > 2.0:
                continue
            if x.fingerprint is not None and y.fingerprint is not None:
                continue  # both fingerprinted and they don't match: different recordings
            pairs[key].reasons.add("metadata")
    return {k: v for k, v in pairs.items() if v.reasons and k not in ignored}


def mastering_difference(a: _Info, b: _Info) -> dict[str, float] | None:
    """How two copies of a recording differ in mastering, by the local analysis; None when they don't (or when either
    isn't analysed)."""
    if a.loudness is None or b.loudness is None:
        return None
    loudness = abs(a.loudness - b.loudness)
    spread = (
        abs(a.loudness_range - b.loudness_range)
        if a.loudness_range is not None and b.loudness_range is not None
        else 0.0
    )
    peak = abs(a.peak - b.peak) if a.peak is not None and b.peak is not None else 0.0
    if (
        loudness >= MASTERING_LOUDNESS_LU
        or spread >= MASTERING_RANGE_LU
        or (peak >= MASTERING_PEAK_DB and loudness >= MASTERING_LOUDNESS_LU / 2)
    ):
        return {"loudness_lu": round(loudness, 1), "range_lu": round(spread, 1), "peak_db": round(peak, 1)}
    return None


def quality_differs(a: _Info, b: _Info) -> bool:
    """Copies of one recording at a different quality (not just another codec at a similar quality)."""
    if a.lossless != b.lossless:
        return True
    if a.sample_rate and b.sample_rate and a.sample_rate != b.sample_rate:
        return True
    if a.lossless:
        return bool(a.bit_depth and b.bit_depth and a.bit_depth != b.bit_depth)
    low, high = sorted((a.bitrate, b.bitrate))
    return bool(low and high / low >= QUALITY_BITRATE_RATIO)


def split_mastering(
    infos: list[_Info], pairs: dict[tuple[uuid.UUID, uuid.UUID], _Pair]
) -> tuple[dict[tuple[uuid.UUID, uuid.UUID], _Pair], dict[tuple[uuid.UUID, uuid.UUID], _Pair]]:
    """Take the pairs whose copies are differently mastered out of the duplicates: they're related recordings (and so
    never merged automatically). Only pairs known to be one recording (fingerprints, ISRC, MusicBrainz) can be another
    mastering of it; identical files stay duplicates whatever the analysis says, and so do metadata-only pairs."""
    by_id = {i.id: i for i in infos}
    duplicates: dict[tuple[uuid.UUID, uuid.UUID], _Pair] = {}
    mastering: dict[tuple[uuid.UUID, uuid.UUID], _Pair] = {}
    for key, pair in pairs.items():
        one_recording = bool(pair.reasons & {"fingerprint", "isrc", "musicbrainz"})
        difference = (
            mastering_difference(by_id[key[0]], by_id[key[1]]) if one_recording and not pair.exact else None
        )
        if difference is None:
            duplicates[key] = pair
        else:
            mastering[key] = _Pair(reasons={"mastering", *pair.reasons}, similarity=pair.similarity)
    return duplicates, mastering


def classify(
    kind: str, member_infos: list[_Info], reasons: set[str], categories: dict[str, tuple[str, bool]]
) -> str:
    """The duplicate class of a group (see ``DUPLICATE_CLASSES``). ``categories``: version type -> (category, keeps the
    original performance)."""
    if kind == "exact":
        return "identical_files"
    if kind == "possible":
        return "similar_metadata"
    if kind != "related":
        pairs = itertools.combinations(member_infos, 2)
        return "quality_variant" if any(quality_differs(a, b) for a, b in pairs) else "re_encode"
    if "mastering" in reasons:
        return "mastering"
    every: list[set[str]] = [set(i.versions) for i in member_infos]
    differing: set[str] = set().union(*every) - set(every[0]).intersection(*every[1:]) if every else set()
    if not differing:
        return "different_recording"
    if differing <= {"remastered"}:
        return "mastering"
    known = [categories[s] for s in differing if s in categories]
    if any(category in ("performance", "arrangement") for category, _ in known):
        return "independent_performance"
    if known and all(same or category in ("edit", "release", "derivative") for category, same in known):
        return "modified_performance"
    return "other_version"


def find_related(
    infos: list[_Info],
    duplicates: dict[tuple[uuid.UUID, uuid.UUID], _Pair],
    ignored: set[tuple[uuid.UUID, uuid.UUID]],
) -> dict[tuple[uuid.UUID, uuid.UUID], _Pair]:
    """Other versions of the same song: same title and primary artist, but not the same recording."""
    related: dict[tuple[uuid.UUID, uuid.UUID], _Pair] = {}
    by_song: dict[tuple[str, str], list[_Info]] = defaultdict(list)
    for info in infos:
        if info.title_key and info.artist_key:
            by_song[(info.title_key, info.artist_key)].append(info)
    for members in by_song.values():
        if len(members) > 50:
            continue  # a generic title shared by dozens of tracks says nothing
        for x, y in itertools.combinations(members, 2):
            key = _key(x.id, y.id)
            if key in duplicates or key in ignored:
                continue
            reasons = {"other_version"} if x.versions != y.versions else {"same_song"}
            score = None
            if x.fingerprint is not None and y.fingerprint is not None:
                score = fp.quick_similarity(x.fingerprint, y.fingerprint)
            related[key] = _Pair(reasons=reasons, similarity=score)
    return related


def _components(pairs: dict[tuple[uuid.UUID, uuid.UUID], _Pair]) -> list[set[uuid.UUID]]:
    parent: dict[uuid.UUID, uuid.UUID] = {}

    def find(x: uuid.UUID) -> uuid.UUID:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        parent[find(a)] = find(b)
    groups: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for node in parent:
        groups[find(node)].add(node)
    return [g for g in groups.values() if len(g) > 1]


def settings(db: Session) -> DuplicateSettings:
    from sonara.services.settings import DuplicateSettings, get_group

    return get_group(db, "duplicates", DuplicateSettings)


def _store_groups(db: Session, pairs: dict[tuple[uuid.UUID, uuid.UUID], _Pair], *, related: bool,
                  counts: dict[str, int], infos: dict[uuid.UUID, _Info] | None = None,
                  categories: dict[str, tuple[str, bool]] | None = None, prefix: str | None = None) -> None:  # fmt: skip
    for members in _components(pairs):
        member_pairs = {k: v for k, v in pairs.items() if k[0] in members and k[1] in members}
        reasons = set().union(*(p.reasons for p in member_pairs.values()))
        sims = [p.similarity for p in member_pairs.values() if p.similarity is not None]
        if related:
            kind, confidence = "related", (max(sims) if sims else 0.5)
        elif all(p.exact for p in member_pairs.values()):
            kind, confidence = "exact", 1.0
        elif all(p.identical for p in member_pairs.values()):
            kind, confidence = "identical", min(sims) if sims else 0.95  # every link must be this strong
        elif reasons & {"isrc", "musicbrainz", "fingerprint", "checksum"}:
            kind, confidence = "same_recording", (max(sims) if sims else 1.0)
        else:
            kind, confidence = "possible", 0.6
        label = prefix if prefix is not None else ("related:" if related else "")
        signature = hashlib.sha1((label + ",".join(sorted(str(m) for m in members))).encode()).hexdigest()  # noqa: S324
        known = [infos[m] for m in members if infos and m in infos]
        duplicate_class = (
            classify(kind, known, reasons, categories or {}) if len(known) == len(members) else None
        )
        group = DuplicateGroup(kind=kind, tier=TIERS[kind], confidence=round(confidence, 3), signature=signature,
                               duplicate_class=duplicate_class)  # fmt: skip
        db.add(group)
        db.flush()
        for member in members:
            mine = [p for k, p in member_pairs.items() if member in k]
            db.add(DuplicateMember(
                group_id=group.id, track_id=member,
                reasons=sorted(set().union(*(p.reasons for p in mine))),
                similarity=max((p.similarity for p in mine if p.similarity is not None), default=None),
            ))  # fmt: skip
        counts[kind] += 1
        if not related:
            from sonara.services import hooks

            hooks.emit(db, "track.duplicate_detected", {"group_id": str(group.id), "kind": kind, "tier": TIERS[kind],
                                                        "duplicate_class": duplicate_class,
                                                        "confidence": round(confidence, 3),
                                                        "track_ids": sorted(str(m) for m in members)})  # fmt: skip


def detect(db: Session) -> dict[str, int]:
    """Rebuild the open duplicate groups (resolved groups and remembered "keep both" pairs stay), then apply
    the automatic action to tier 1 and 2 groups when one is configured."""
    cfg = settings(db)
    db.execute(delete(DuplicateGroup).where(DuplicateGroup.status == "open"))
    if cfg.action == "ignore":
        db.flush()
        return {}
    infos = _load(db)
    ignored = {(a, b) for a, b in db.execute(select(DuplicateIgnore.track_a, DuplicateIgnore.track_b)).all()}
    pairs, mastering = split_mastering(infos, find_pairs(infos, ignored))
    counts: dict[str, int] = defaultdict(int)
    by_id = {i.id: i for i in infos}
    categories = {slug: (category, same) for slug, category, same in db.execute(
        select(RecordingVersionType.slug, RecordingVersionType.category, RecordingVersionType.same_performance))}  # fmt: skip
    _store_groups(db, pairs, related=False, counts=counts, infos=by_id, categories=categories)
    if cfg.show_related:
        related = find_related(infos, pairs | mastering, ignored)
        _store_groups(db, related, related=True, counts=counts, infos=by_id, categories=categories)
        # Differently mastered copies are groups of their own (other versions of the song are grouped above).
        _store_groups(db, mastering, related=True, counts=counts, infos=by_id, categories=categories,
                      prefix="mastering:")  # fmt: skip
    db.flush()
    if cfg.action in AUTOMATIC:
        resolved = auto_resolve(db, cfg)
        if resolved:
            counts["auto_resolved"] = resolved
    return dict(counts)


def choose(db: Session, track_ids: list[uuid.UUID], rule: str) -> uuid.UUID:
    """Which track a merge keeps under an automatic rule."""
    infos = _load(db, track_ids, fingerprints=False)
    if not infos:
        return track_ids[0]
    if rule == "keep_original":
        return min(infos, key=lambda i: (i.added, str(i.id))).id
    if rule == "keep_smallest":
        return min(infos, key=lambda i: (i.size or 0, str(i.id))).id
    if rule == "prefer_lossless":  # a lossless file likely made from a lossy source isn't preferred (QD24)
        return min(infos, key=lambda i: (not (i.lossless and i.suspect < 2), i.added, str(i.id))).id
    _annotate(db, infos)
    return _pick(infos).id


def auto_resolve(db: Session, cfg: DuplicateSettings) -> int:
    """Resolve open tier 1 and tier 2 groups at or above the confidence threshold with the configured action."""
    from sonara.services import audit, notifications
    from sonara.services.versions import merging

    groups = list(db.scalars(
        select(DuplicateGroup).where(DuplicateGroup.status == "open", DuplicateGroup.tier <= 2,
                                     DuplicateGroup.confidence >= cfg.min_confidence)
    ))  # fmt: skip
    done = moved = 0
    problem: str | None = None
    for group in groups:
        try:
            with db.begin_nested():
                if cfg.action == "keep_both":
                    keep_both(db, None, group)
                else:
                    ids = [m.track_id for m, _ in members(db, group)]
                    if merging.conflicts(db, ids):
                        continue  # different confirmed versions or songs: a person decides
                    rule = "keep_best" if cfg.action == "quarantine" else cfg.action
                    summary = merge(db, None, group, keep_track_id=choose(db, ids, rule),
                                    remove_files=cfg.action == "quarantine" or cfg.move_files)  # fmt: skip
                    moved += int(str(summary.get("files_moved_to_trash", 0)))
                    problem = problem or (
                        str(summary["backup_problem"]) if summary.get("backup_problem") else None
                    )
            done += 1
        except (Conflict, ProtectionBlocked):  # blocked: Sonara Vault couldn't protect it, so it stays open
            continue
    if done:
        audit.record(
            db,
            "duplicates.auto_resolve",
            details={"action": cfg.action, "groups": done, "files_backed_up": moved},
        )
        notifications.notify_permission(
            db, "library.manage", "library", f"{done} duplicate {'group' if done == 1 else 'groups'} resolved automatically",
            f"Rule: {cfg.action.replace('_', ' ')}." + (f" {moved} files moved to the backup folder." if moved else "")
            + (f" The other copies stayed in the library: {problem}" if problem else ""),
            data={"kind": "duplicates"}, group_key="duplicates:auto",
        )  # fmt: skip
    return done


# --- reading --------------------------------------------------------------------------------------------------


def get_group(db: Session, group_id: uuid.UUID) -> DuplicateGroup:
    group = db.get(DuplicateGroup, group_id)
    if group is None:
        raise NotFound("Duplicate group not found.")
    return group


def members(db: Session, group: DuplicateGroup) -> list[tuple[DuplicateMember, Track]]:
    return [
        (m, t)
        for m, t in db.execute(
            select(DuplicateMember, Track)
            .join(Track, Track.id == DuplicateMember.track_id)
            .where(DuplicateMember.group_id == group.id)
        ).all()
    ]


def members_of(
    db: Session, group_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[DuplicateMember, Track]]]:
    """The members of several groups in one query."""
    out: dict[uuid.UUID, list[tuple[DuplicateMember, Track]]] = {g: [] for g in group_ids}
    if not group_ids:
        return out
    for member, track in db.execute(
        select(DuplicateMember, Track).join(Track, Track.id == DuplicateMember.track_id)
        .where(DuplicateMember.group_id.in_(group_ids))
    ).all():  # fmt: skip
        out[member.group_id].append((member, track))
    return out


def best_of(infos: dict[uuid.UUID, _Info], track_ids: list[uuid.UUID]) -> uuid.UUID:
    """The best-quality track among ``track_ids`` (from infos already loaded)."""
    known = [infos[i] for i in track_ids if i in infos]
    return _pick(known).id if known else track_ids[0]


def qualities(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, _Info]:
    """The quality facts of these tracks' primary files, ranked under their quality profiles (for :func:`best_of`)."""
    infos = _load(db, track_ids, fingerprints=False)
    _annotate(db, infos)
    return {i.id: i for i in infos}


def resolve_many(db: Session, user: User, group_ids: list[uuid.UUID], *, action: str,
                 remove_files: bool) -> dict[str, object]:  # fmt: skip
    """Resolve several groups at once: ``keep_suggested`` merges each into its best-quality track (related versions
    can't be merged and are skipped, and so are groups with a warning, to be resolved one by one), ``keep_both``
    keeps every track (for related versions: dismisses them). Groups already resolved are skipped. Each group is its
    own step, so one that can't be resolved doesn't stop the rest."""
    from sonara.services.versions import merging

    resolved = merged = moved = left = skipped = 0
    problem: str | None = None
    for group_id in group_ids:
        group = db.get(DuplicateGroup, group_id)
        if group is None or group.status != "open" or (action == "keep_suggested" and group.tier >= 4):
            skipped += 1
            continue
        if action == "keep_suggested" and merging.conflicts(db, [m.track_id for m, _ in members(db, group)]):
            skipped += 1  # different confirmed versions or songs: merged only one by one, after a look
            continue
        try:
            with db.begin_nested():
                if action == "keep_both":
                    keep_both(db, user, group)
                else:
                    summary = merge(db, user, group, keep_track_id=None, remove_files=remove_files)
                    merged += int(str(summary["merged"]))
                    moved += int(str(summary["files_moved_to_trash"]))
                    left += int(str(summary["files_left_in_place"]))
                    problem = problem or (
                        str(summary["backup_problem"]) if summary.get("backup_problem") else None
                    )
            resolved += 1
        except (Conflict, ProtectionBlocked):
            skipped += 1
    return {"resolved": resolved, "skipped": skipped, "merged": merged, "files_moved_to_trash": moved,
            "files_left_in_place": left, "backup_problem": problem}  # fmt: skip


def best_track(db: Session, track_ids: list[uuid.UUID]) -> uuid.UUID:
    # Only the group's tracks (this runs for every group a page shows; reading the whole library each time was slow).
    infos = _load(db, track_ids, fingerprints=False)
    if not infos:
        return track_ids[0]
    _annotate(db, infos)
    return _pick(infos).id


def list_groups(db: Session, *, status: str, limit: int, offset: int,
                tier: int | None = None) -> tuple[list[DuplicateGroup], int]:  # fmt: skip
    """Groups of one tier, or of tiers 1-3 (the duplicates) when no tier is given."""
    from sqlalchemy import func

    base = select(DuplicateGroup).where(DuplicateGroup.status == status)
    base = base.where(DuplicateGroup.tier == tier) if tier else base.where(DuplicateGroup.tier <= 3)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    order = (DuplicateGroup.tier, DuplicateGroup.confidence.desc(), DuplicateGroup.created_at)
    return list(db.scalars(base.order_by(*order).limit(limit).offset(offset))), int(total)


def tier_counts(db: Session, *, status: str) -> dict[str, int]:
    from sqlalchemy import func

    rows = db.execute(select(DuplicateGroup.tier, func.count()).where(DuplicateGroup.status == status)
                      .group_by(DuplicateGroup.tier)).all()  # fmt: skip
    found = {int(tier): int(count) for tier, count in rows}
    return {str(tier): found.get(tier, 0) for tier in (1, 2, 3, 4)}


# --- resolving ------------------------------------------------------------------------------------------------


def keep_both(db: Session, user: User | None, group: DuplicateGroup) -> DuplicateGroup:
    """Keep every track (for related recordings: dismiss the suggestion). Remembered for these pairs."""
    if group.status != "open":
        raise Conflict("This duplicate group was already resolved.")
    ids = [m.track_id for m, _ in members(db, group)]
    for a, b in itertools.combinations(ids, 2):
        first, second = _key(a, b)
        db.execute(insert(DuplicateIgnore).values(track_a=first, track_b=second,
                                                  created_by_id=user.id if user else None)
                   .on_conflict_do_nothing())  # fmt: skip
    group.status, group.resolution = "resolved", "kept_both"
    group.resolved_at, group.resolved_by_id = utcnow(), user.id if user else None
    db.flush()
    return group


def merge_track_into(db: Session, source_id: uuid.UUID, target_id: uuid.UUID, *, user_id: uuid.UUID | None = None,
                     group_id: uuid.UUID | None = None, keep_release: bool = False) -> dict[str, object]:  # fmt: skip
    """Fold ``source`` into ``target``: files, playlists, favorites, ratings, statistics and history move, and so do
    its version types, credits and recording relationships (returns what happened to those). With ``keep_release``
    (duplicate merges), the source's album, when it isn't the target's, keeps the recording as an appearance
    (``track_releases``), as do the albums the source already appeared on."""
    from sonara.services.versions import merging

    carried = merging.carry_over(db, source_id, target_id, user_id=user_id, group_id=group_id)
    params = {"s": source_id, "t": target_id}
    if keep_release:
        kept = db.execute(text(
            "INSERT INTO track_releases (track_id, album_id, disc_number, track_number, source, created_at)"
            " SELECT CAST(:t AS uuid), x.album_id, x.disc_number, x.track_number, x.source, x.created_at FROM ("
            "   SELECT s.album_id, s.disc_number, s.track_number, 'merge' AS source, now() AS created_at"
            "     FROM tracks s WHERE s.id = :s AND s.album_id IS NOT NULL"
            "   UNION ALL SELECT r.album_id, r.disc_number, r.track_number, r.source, r.created_at"
            "     FROM track_releases r WHERE r.track_id = :s) AS x"
            " WHERE x.album_id IS DISTINCT FROM (SELECT album_id FROM tracks WHERE id = :t)"
            " ON CONFLICT DO NOTHING"), params)  # fmt: skip
        carried["releases_kept"] = int(kept.rowcount or 0)  # type: ignore[attr-defined]
    # people with imported plays on either recording: their statistics are rebuilt below with the combination rule
    # (a sum would double-count, and imported plays must never turn into native ones and fire milestones)
    imported = set(db.scalars(text(
        "SELECT user_id FROM user_track_statistics WHERE track_id IN (:s, :t)"
        " AND (imported_play_count > 0 OR imported_listened_ms > 0)"
        " UNION SELECT user_id FROM imported_play_statistics WHERE track_id IN (:s, :t)"), params))  # fmt: skip
    from sonara.services.timemachine import aggregates as timemachine_aggregates

    # Phase 41: the source's plays move to the target: Time Machine rebuilds the months they're in
    timemachine_aggregates.invalidate_tracks(db, [source_id])
    statements = [
        "UPDATE audio_files SET track_id = :t WHERE track_id = :s",
        "UPDATE playlist_entries SET track_id = :t WHERE track_id = :s",
        "UPDATE playback_queue_entries SET track_id = :t WHERE track_id = :s",
        "UPDATE listening_events SET track_id = :t WHERE track_id = :s",
        "UPDATE download_jobs SET result_track_id = :t WHERE result_track_id = :s",
        "UPDATE import_entries SET track_id = :t WHERE track_id = :s",
        "UPDATE subscription_entries SET track_id = :t WHERE track_id = :s",
        "DELETE FROM favorites s USING favorites d WHERE s.entity_type = 'track' AND s.entity_id = :s"
        " AND d.entity_type = 'track' AND d.entity_id = :t AND s.user_id = d.user_id",
        "UPDATE favorites SET entity_id = :t WHERE entity_type = 'track' AND entity_id = :s",
        "INSERT INTO user_ratings (user_id, track_id, rating, updated_at)"
        " SELECT user_id, :t, rating, updated_at FROM user_ratings WHERE track_id = :s ON CONFLICT DO NOTHING",
        # the song's own EQ, unless the person has one for the copy that stays
        "INSERT INTO track_eq (user_id, track_id, mode, preamp_db, bands, created_at, updated_at)"
        " SELECT user_id, :t, mode, preamp_db, bands, created_at, updated_at FROM track_eq WHERE track_id = :s"
        " ON CONFLICT DO NOTHING",
        "INSERT INTO user_track_statistics (user_id, track_id, play_count, complete_count, partial_count,"
        " skip_count, total_listened_ms, last_played_at, imported_play_count, imported_listened_ms)"
        " SELECT user_id, :t, play_count, complete_count, partial_count, skip_count, total_listened_ms,"
        " last_played_at, imported_play_count, imported_listened_ms FROM user_track_statistics WHERE track_id = :s"
        " ON CONFLICT (user_id, track_id) DO UPDATE SET"
        " play_count = user_track_statistics.play_count + EXCLUDED.play_count,"
        " complete_count = user_track_statistics.complete_count + EXCLUDED.complete_count,"
        " partial_count = user_track_statistics.partial_count + EXCLUDED.partial_count,"
        " skip_count = user_track_statistics.skip_count + EXCLUDED.skip_count,"
        " total_listened_ms = user_track_statistics.total_listened_ms + EXCLUDED.total_listened_ms,"
        " last_played_at = GREATEST(user_track_statistics.last_played_at, EXCLUDED.last_played_at),"
        " imported_play_count = user_track_statistics.imported_play_count + EXCLUDED.imported_play_count,"
        " imported_listened_ms = user_track_statistics.imported_listened_ms + EXCLUDED.imported_listened_ms",
    ]
    for statement in statements:
        db.execute(text(statement), params)
    from sonara.services import preference_changes

    preference_changes.merged(db, "track", source_id, target_id)  # Phase 43: when it was liked, rated, added
    from sonara.services.collections import merges as collection_merges

    collection_merges.on_track_merge(
        db, source_id, target_id
    )  # Phase 35: matches, requirements, missing recordings
    from sonara.services.quality import merges as quality_merges

    quality_merges.on_track_merge(
        db, source_id, target_id
    )  # Phase 36: status, watchlist, candidates, history
    from sonara.services.migrate import merges as migrate_merges

    migrate_merges.on_track_merge(db, source_id, target_id)  # Phase 38: source mappings, imported play counts
    from sonara.services.blend import merges as blend_merges

    blend_merges.on_track_merge(
        db, source_id, target_id
    )  # Phase 42: votes, vetoes, pins, playlists of Blends
    from sonara.services.insights import merges as insights_merges

    insights_merges.merged(db, "track", source_id, target_id)  # Phase 43: saved filters, dashboards, reports
    from sonara.services.visualizer import merges as visualizer_merges

    visualizer_merges.merged(db, "track", source_id, target_id)  # Phase 44: rules and timelines
    from sonara.services import acquisition_log

    acquisition_log.move_track(db, source_id, target_id)  # Phase 43: where its files came from
    if imported:
        from sonara.services import privacy

        for person in sorted(imported):
            privacy.rebuild_track_statistics(db, person, [target_id])
    db.execute(
        delete(MetadataLock).where(MetadataLock.entity_type == "track", MetadataLock.entity_id == source_id)
    )
    db.execute(update(Track).where(Track.id == source_id).values(primary_audio_file_id=None))
    title = db.execute(delete(Track).where(Track.id == source_id).returning(Track.title)).scalar()
    refresh_availability(db, [target_id])
    if title is not None:
        from sonara.services import hooks

        hooks.emit(db, "track.removed", {"track_id": str(source_id), "title": title, "reason": "merged",
                                         "merged_into": str(target_id)})  # fmt: skip
    return carried


# --- the backup folder ----------------------------------------------------------------------------------------


def backup_base(cfg: DuplicateSettings) -> Path:
    """Where merges move the other copies: the chosen folder, or ``duplicates`` in the quarantine folder."""
    return (
        Path(cfg.backup_folder)
        if cfg.backup_folder
        else get_settings().resolved_quarantine_dir / "duplicates"
    )


def _scanned_folders(db: Session) -> list[tuple[str, Path]]:
    """Folders Sonara reads music from: the libraries, the inbox folders and the downloads folder."""
    from sonara.services.inbox.service import folders as inbox_folders
    from sonara.services.settings import InboxSettings, get_group

    found = [(f"the library “{r.name}”", Path(r.path)) for r in db.scalars(select(LibraryRoot))
             if not r.path.startswith("storage://")]  # a remote library has no folder  # fmt: skip
    found += [
        (f"the inbox folder “{f.name}”", f.path)
        for f in inbox_folders(db, get_group(db, "inbox", InboxSettings))
    ]
    found.append(("the downloads folder", get_settings().resolved_downloads_dir))
    return found


def backup_folder_problem(db: Session, folder: str | None) -> str | None:
    """Why ``folder`` can't hold the copies merges move out (None when it can). It must be inside /data, a library
    location (``SONARA_LIBRARY_BASES``) or the quarantine folder, outside every folder Sonara scans, and writable."""
    if not folder:
        return None
    cfg = get_settings()
    bases = [cfg.data_dir, *cfg.library_bases, cfg.resolved_quarantine_dir]
    try:
        resolved, _ = resolve_within_bases(folder, bases)
    except PathNotAllowed:
        allowed = ", ".join(str(b) for b in bases)
        return f"Choose a folder inside {allowed} (in Docker, mount the folder there first)."
    for name, path in _scanned_folders(db):
        if paths_overlap(resolved, Path(os.path.realpath(path))):
            return f"It overlaps {name} ({path}), which Sonara scans: the copies would come back as tracks."
    existing = next((p for p in (resolved, *resolved.parents) if p.exists()), None)
    if existing is None or not existing.is_dir():
        return "That isn't a folder."
    if not os.access(existing, os.W_OK | os.X_OK):
        return f"Sonara can't write to {existing}. Check the folder's owner (PUID/PGID in Docker)."
    return None


def _back_up(db: Session, audio: AudioFile, root: LibraryRoot, base: Path, *, group: DuplicateGroup | None,
             kept: Track, user: User | None, reason: str = "duplicate_merge") -> DuplicateBackup:  # fmt: skip
    """Move a merged copy into the backup folder (``base/date/library/its path``) and remember where it was.
    Phase 35: Sonara Collections' confirmed media cleanup moves files here too (no group; ``kept`` is the track the
    file belonged to), so they're restorable the same way."""
    from sonara.services.storage import media

    if media.is_remote_root(root):
        return _back_up_remote(db, audio, root, base, group=group, kept=kept, user=user, reason=reason)
    path = safe_join(Path(root.path), audio.relative_path)
    stamp = datetime.now().strftime("%Y%m%d")
    destination = safe_join(
        base, f"{stamp}/{sanitize_component(root.name or str(root.id))}/{audio.relative_path}"
    )
    destination = destination.with_name(f"{destination.stem}.{audio.id.hex[:8]}{destination.suffix}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(destination))
    # Sonara Storage: when a routing rule places archived files on a location, the copy goes there (verified) and
    # the local one is removed; otherwise it stays in the backup folder.
    from sonara.services.storage.jobs import archive

    try:
        remote = archive.offload(
            db, destination, key_parts=["duplicates", *destination.relative_to(base).parts]
        )
    except ValueError:
        remote = None
    backup = DuplicateBackup(group_id=group.id if group else None, track_id=kept.id, library_root_id=root.id,
                             root_name=root.name[:200],
                             relative_path=audio.relative_path, backup_path=remote[1] if remote else str(destination),
                             title=kept.title[:500], artist=_artist_name(db, kept)[:500], size_bytes=audio.size_bytes,
                             moved_by_id=user.id if user else None,
                             storage_location_id=remote[0].id if remote else None,
                             object_key=remote[1] if remote else None)  # fmt: skip
    db.add(backup)
    return backup


def _back_up_remote(db: Session, audio: AudioFile, root: LibraryRoot, base: Path, *, group: DuplicateGroup | None,
                    kept: Track, user: User | None, reason: str = "duplicate_merge") -> DuplicateBackup:  # fmt: skip
    """Phase 31: a merged copy in a remote library. Storage routing chooses where archived files go
    (``storage.routing.choose_location(content_type="archived")``; none means the backup folder, as for folder
    libraries). The copy there is verified before the object leaves the library."""
    from sonara.services.storage import media, objects
    from sonara.services.storage import routing as storage_routing
    from sonara.services.storage.base import ChecksumMismatch

    stamp = datetime.now().strftime("%Y%m%d")
    relative = f"{stamp}/{sanitize_component(root.name or str(root.id))}/{audio.relative_path}"
    stem, dot, ext = relative.rpartition(".")
    relative = (
        f"{stem}.{audio.id.hex[:8]}.{ext}" if dot and "/" not in ext else f"{relative}.{audio.id.hex[:8]}"
    )
    context = storage_routing.context_for(db, audio)
    context.content_type = "archived"
    location = storage_routing.choose_location(db, context, default=None)
    common = {"group_id": group.id if group else None, "track_id": kept.id, "library_root_id": root.id, "root_name": root.name[:200],
              "relative_path": audio.relative_path, "title": kept.title[:500],
              "artist": _artist_name(db, kept)[:500], "size_bytes": audio.size_bytes,
              "moved_by_id": user.id if user else None}  # fmt: skip
    if location is None:
        destination = safe_join(base, relative)
        _info, digest = media.fetch_to(db, audio, destination)
        if audio.content_hash is not None and digest != audio.content_hash:
            destination.unlink(missing_ok=True)
            raise ChecksumMismatch("The downloaded copy doesn't match the library file.")
        backup = DuplicateBackup(**common, backup_path=str(destination))
    else:
        key = f"duplicates/{relative}"
        objects.copy(db, media.root_location(db, root), audio.relative_path, location, key,
                     sha256=audio.content_hash, if_none_match=True)  # fmt: skip
        backup = DuplicateBackup(**common, backup_path=f"{location.name}: {key}",
                                 storage_location_id=location.id, object_key=key)  # fmt: skip
    media.delete_primary(db, audio, actor=user, reason=reason)
    db.add(backup)
    return backup


def _where(db: Session, backup: DuplicateBackup) -> str:
    """Where a backed-up copy is, in words."""
    if backup.storage_location_id is None:
        return backup.backup_path
    from sonara.models import StorageLocation

    location = db.get(StorageLocation, backup.storage_location_id)
    return f"{backup.object_key} on “{location.name if location else 'a deleted storage location'}”"


def _artist_name(db: Session, track: Track) -> str:
    name = db.scalar(select(Artist.name).join(TrackArtist, TrackArtist.artist_id == Artist.id)
                     .where(TrackArtist.track_id == track.id, TrackArtist.role == "primary")
                     .order_by(TrackArtist.position).limit(1))  # fmt: skip
    return name or ""


def list_backups(
    db: Session, *, status: str | None, limit: int, offset: int
) -> tuple[list[DuplicateBackup], int]:
    from sqlalchemy import func

    base = select(DuplicateBackup)
    if status:
        base = base.where(DuplicateBackup.status == status)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = db.scalars(
        base.order_by(DuplicateBackup.created_at.desc(), DuplicateBackup.id).limit(limit).offset(offset)
    )
    return list(rows), int(total)


def get_backup(db: Session, backup_id: uuid.UUID) -> DuplicateBackup:
    backup = db.get(DuplicateBackup, backup_id)
    if backup is None:
        raise NotFound("Backed-up file not found.")
    return backup


def restore(db: Session, user: User | None, backup: DuplicateBackup) -> DuplicateBackup:
    """Move a backed-up copy back to its place in its library (``name (2).ext`` if that's taken) and scan the
    library, so it's a track again (and a duplicate again, until you decide otherwise)."""
    from sonara.services.library import scanner
    from sonara.services.library.organize import unique_path

    if backup.status != "backed_up":
        raise Conflict("This file was put back already.")
    root = db.get(LibraryRoot, backup.library_root_id) if backup.library_root_id else None
    if root is None:
        raise Conflict(f"Its library was removed. The file is still at {_where(db, backup)}.")
    if root.read_only:
        raise Conflict(
            f"The library “{root.name}” is read-only now. The file is still at {_where(db, backup)}."
        )
    from sonara.services.storage import media

    if backup.storage_location_id is not None or media.is_remote_root(root):
        relative = _restore_remote(db, backup, root, user)
        backup.status, backup.restored_at, backup.restored_path = "restored", utcnow(), relative
        scanner.request_scan(db, root_id=root.id, kind="incremental", trigger="manual", requested_by=user)
        db.flush()
        return backup
    source = Path(backup.backup_path)
    if not source.is_file():
        raise Conflict(f"The file is no longer in the backup folder ({source}).")
    library = Path(os.path.realpath(root.path))
    safe_join(library, backup.relative_path)  # still a path inside the library
    relative = unique_path(library, backup.relative_path)
    target = safe_join(library, relative)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
    except OSError as exc:
        raise Conflict(f"Could not move it back: {exc.strerror or exc}.") from exc
    backup.status, backup.restored_at, backup.restored_path = "restored", utcnow(), relative
    scanner.request_scan(db, root_id=root.id, kind="incremental", trigger="manual", requested_by=user)
    db.flush()
    return backup


def _restore_remote(db: Session, backup: DuplicateBackup, root: LibraryRoot, user: User | None) -> str:
    """Phase 31: put back a copy that is (or was) in remote storage. From a storage location: a verified copy into
    the library (a remote one, or a folder), then the backed-up object goes. From the backup folder into a remote
    library: a verified upload, then the local copy goes. Returns the path it got in the library."""
    from sonara.models import StorageLocation
    from sonara.services.library.organize import unique_path
    from sonara.services.storage import media, objects
    from sonara.services.storage.base import StorageError

    try:
        if backup.storage_location_id is None:  # in the backup folder; the library is remote
            source = Path(backup.backup_path)
            if not source.is_file():
                raise Conflict(f"The file is no longer in the backup folder ({source}).")
            return media.store_new(db, root, backup.relative_path, source, move=True).relative_path
        location = db.get(StorageLocation, backup.storage_location_id)
        if location is None or not backup.object_key:
            raise Conflict("The storage location holding the backed-up file is gone.")
        if media.is_remote_root(root):
            library = media.check_writable(db, root)
            relative = media.unique_key(db, root, backup.relative_path)
            objects.copy(db, location, backup.object_key, library, relative, if_none_match=True)
        else:
            base = Path(os.path.realpath(root.path))
            relative = unique_path(base, backup.relative_path)
            objects.get_to_file(db, location, backup.object_key, safe_join(base, relative))
        objects.delete(db, location, backup.object_key, actor=user, reason="duplicate_restore",
                       size=backup.size_bytes)  # fmt: skip
        return relative
    except StorageError as exc:
        raise Conflict(f"Could not put it back: {exc.message}") from exc


def merge(db: Session, user: User | None, group: DuplicateGroup, *, keep_track_id: uuid.UUID | None,
          remove_files: bool) -> dict[str, object]:  # fmt: skip
    if group.status != "open":
        raise Conflict("This duplicate group was already resolved.")
    if group.tier >= 4:
        raise Conflict(
            "Related recordings are different recordings and can't be merged; dismiss them instead."
        )
    ids = [m.track_id for m, _ in members(db, group)]
    if len(ids) < 2:
        raise Conflict("This group has fewer than two tracks left.")
    keep = keep_track_id or best_track(db, ids)
    if keep not in ids:
        raise ValidationFailed({"keep_track_id": ["choose one of the group's tracks"]})
    from sonara.services.vault import protection
    from sonara.services.versions import merging

    entities: list[tuple[str, str]] = [("track", str(t)) for t in ids]
    if remove_files:
        entities += [
            ("audio_file", str(a))
            for a in db.scalars(select(AudioFile.id).where(AudioFile.track_id.in_(ids)))
        ]
    operation = protection.guard(db, "duplicates.merge", actor_id=user.id if user else None,
                                 origin=protection.current_origin(), entities=entities,
                                 summary=f"Merging {len(ids)} duplicate recordings")  # fmt: skip
    warnings = merging.conflicts(db, ids)  # a person chose to merge anyway; said again in the result
    dropped: list[object] = []
    for track_id in ids:
        if track_id != keep:
            carried = merge_track_into(db, track_id, keep, user_id=user.id if user else None, group_id=group.id,
                                       keep_release=True)  # fmt: skip
            dropped += list(carried.get("dropped") or [])  # type: ignore[call-overload]
    db.flush()
    removed, skipped, problem = 0, 0, None
    if remove_files:
        kept = db.get(Track, keep)
        assert kept is not None
        cfg = settings(db)
        base = backup_base(cfg)
        # Checked again at every merge: a library or inbox folder added since must not get the copies back.
        problem = backup_folder_problem(db, str(base))
        for audio in list(db.scalars(select(AudioFile).where(AudioFile.track_id == keep))):
            if audio.id == kept.primary_audio_file_id or audio.status != "present":
                continue
            root = db.get(LibraryRoot, audio.library_root_id)
            if problem or root is None or root.read_only:
                skipped += 1
                continue
            try:
                backup = _back_up(db, audio, root, base, group=group, kept=kept, user=user)
            except (OSError, PathNotAllowed, StorageError) as exc:
                logger.warning("could not move duplicate to the backup folder",
                               extra={"audio_file_id": str(audio.id), "reason": str(exc)})  # fmt: skip
                skipped += 1
                continue
            logger.info(
                "duplicate moved to the backup folder",
                extra={"audio_file_id": str(audio.id), "to": backup.backup_path},
            )
            db.delete(audio)
            removed += 1
        db.flush()
    group.status, group.resolution = "resolved", "merged"
    group.resolved_at, group.resolved_by_id = utcnow(), user.id if user else None
    from sonara.services.discovery.smart import mark_dirty

    mark_dirty(db)
    db.flush()
    protection.finish(db, operation.id, status="completed")
    return {"kept_track_id": keep, "merged": len(ids) - 1, "files_moved_to_trash": removed,
            "files_left_in_place": skipped, "backup_problem": problem, "warnings": warnings,
            "dropped_links": len(dropped)}  # fmt: skip
