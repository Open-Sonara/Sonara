"""Recording identity (builder MI; decisions §7, spec §54.13, §54.14): resolve normalized track records to Sonara's
recordings through mappings, paths, checksums, identifiers and Collections' set-based matcher, with the §48 version
veto on every path. Used by every category that refers to recordings (ML, MH, MS through their records, MP).

Contract of :func:`resolve` (any number of records, matched in batches of at most 3,000; same order as given; nothing
silently truncated): (1) an existing mapping with a person's decision wins; (2) exact: ``paths.map`` → ``audio_files``,
or checksum; (3) identifiers in bulk (MusicBrainz recording id, ISRC, ``track_external_ids`` of global providers); (4)
scored candidates; (5) the version veto, including on identifier hits (a derivative's assignment beats an original's
ISRC: ``conflicting``). Never original↔cover/remix/nightcore/live by title. Writes mappings (scoped by source and
source user) unless ``write_mappings`` is false; global ids go to ``track_external_ids`` only for exact/verified
matches.

**Without a source** (``source=None``; Sonara Vault matching a recovery point's recordings against the live library,
VG30): no mappings are read or written, no paths are mapped, nothing goes to ``track_external_ids`` and no reference
recordings are kept; checksums also match the SHA-256 Vault recorded for live files (``vault_protected_assets``), since
``audio_files.content_hash`` isn't always filled. The same code then scores identifiers and candidates.

**States** (decisions §7, §54.13): ``exact`` the same file (a mapped path or the file's checksum); ``verified`` an
identifier with no version conflict, a verified fingerprint of the same file, or a person's confirmation; ``high`` the
scoring's automatic band with corroboration (the length); ``review`` the automatic band without corroboration or two
near-equal candidates; ``possible`` the review band; ``conflicting`` an identifier that names another version (a
nightcore edit carrying the original's ISRC); ``unmatched``; ``skipped``/``rejected`` a person's decision. Only
``exact``, ``verified`` and ``high`` give a writer a track (:meth:`Resolution.usable`).

**Options** come from the plan's ``matching`` (``plan.matching``, all optional): ``auto_threshold`` and
``review_threshold`` (default: the server's matching settings), ``methods`` (``path``, ``checksum``, ``identifiers``,
``fingerprint``, ``metadata``: each on unless false), ``review_candidates`` (review items for candidates and conflicts,
default on), ``review_unmatched`` (review items for recordings with no candidate, default off) and
``reference_unmatched`` (keep recordings that aren't in the library as references so playlists, favorites and history
can point at them, default on).

The ``library`` category (registered here) runs identity over the source's tracks: mappings for recordings, albums and
artists (never creating a track, an album or an artist: MD7, MD17), reference recordings for what isn't in the
library, and review items for what a person has to decide.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import (
    Album,
    Artist,
    ArtistAlias,
    AudioFile,
    ExternalRecording,
    Favorite,
    ImportedPlayStatistic,
    ListeningEvent,
    MigrationJob,
    MigrationJournalEntry,
    MigrationPlan,
    MigrationSource,
    MigrationSourceMapping,
    PlaylistEntry,
    RecordingFingerprint,
    Track,
    TrackArtist,
    TrackExternalId,
    User,
    UserRating,
)
from sonara.services.migrate import journal, mappings, reviews
from sonara.services.migrate.base import NotSupported
from sonara.services.migrate.records import TrackRecord, source_key

logger = logging.getLogger("sonara.migrate.identity")

BATCH = 3000  # engine.IDENTITY_BATCH_MAX: one Collections matcher call scores at most this many (MAX_SCORED)
GLOBAL_PROVIDERS = (
    "spotify",
    "tidal",
    "deezer",
)  # globally unique track ids (MD8); server-local ids stay in mappings
USABLE = ("exact", "verified", "high")
VERIFIED_FINGERPRINT = 0.9
NEAR_TIE = 0.02  # two automatic-band candidates this close are for a person to choose between
CANDIDATES_KEPT = 5
EXTERNAL_ID_SOURCE = "migration"
METHOD_OF = {"musicbrainz_recording_id": "mbid", "musicbrainz_track_id": "mbid", "isrc": "isrc"}
VARIOUS = frozenset(
    {"various artists", "various", "va", "verschiedene interpreten", "artistes divers", "varios artistas"}
)
METHODS = ("path", "checksum", "identifiers", "fingerprint", "metadata")


@dataclass(slots=True)
class Resolution:
    """What a track record is in Sonara. ``state`` is a mapping state (``exact``, ``verified``, ``high``,
    ``possible``, ``conflicting``, ``unmatched``, ``review``, ``skipped``, ``rejected``); ``track_id`` is set for
    matches a writer may use (``exact``, ``verified``, ``high``, and decided ``confirmed``), ``external_recording_id``
    for reference-only recordings (unmatched kept as references)."""

    source_key: str
    state: str
    track_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    confidence: float | None = None
    method: str | None = None
    mapping_id: uuid.UUID | None = None
    reason: str | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)

    def usable(self) -> bool:
        return self.track_id is not None and self.state in ("exact", "verified", "high")


@dataclass(slots=True)
class MatchOptions:
    """A plan's matching options (``plan.matching``) with the server's defaults filled in."""

    auto_threshold: int = 95
    review_threshold: int = 80
    methods: dict[str, bool] = field(default_factory=lambda: dict.fromkeys(METHODS, True))
    review_candidates: bool = True
    review_unmatched: bool = False
    reference_unmatched: bool = True

    def on(self, method: str) -> bool:
        return self.methods.get(method, True)


def match_options(db: Session, plan: MigrationPlan | None) -> MatchOptions:
    """The plan's ``matching`` options over the server's matching thresholds (invalid values fall back)."""
    from sonara.services.imports.service import thresholds

    base = thresholds(db)
    raw = dict((plan.matching if plan is not None else None) or {})
    opts = MatchOptions(auto_threshold=base.auto, review_threshold=base.review)
    for name in ("auto_threshold", "review_threshold"):
        value = raw.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and 50 <= value <= 100:
            setattr(opts, name, value)
    if opts.review_threshold > opts.auto_threshold:
        opts.review_threshold = opts.auto_threshold
    methods = raw.get("methods")
    if isinstance(methods, dict):
        for name in METHODS:
            if isinstance(methods.get(name), bool):
                opts.methods[name] = methods[name]
    for name in ("review_candidates", "review_unmatched", "reference_unmatched"):
        if isinstance(raw.get(name), bool):
            setattr(opts, name, raw[name])
    return opts


def validate_matching(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Check a plan's ``matching`` options (the wizard's Matching step); returns the cleaned dict."""
    raw = dict(raw or {})
    out: dict[str, Any] = {}
    errors: dict[str, list[str]] = {}
    for name in ("auto_threshold", "review_threshold"):
        if name in raw and raw[name] is not None:
            value = raw[name]
            if not isinstance(value, int) or isinstance(value, bool) or not 50 <= value <= 100:
                errors[f"matching.{name}"] = ["a whole number from 50 to 100"]
            else:
                out[name] = value
    if (
        "auto_threshold" in out
        and "review_threshold" in out
        and out["review_threshold"] > out["auto_threshold"]
    ):
        errors["matching.review_threshold"] = ["at most the automatic threshold"]
    if "methods" in raw and raw["methods"] is not None:
        if not isinstance(raw["methods"], dict):
            errors["matching.methods"] = ["an object"]
        else:
            unknown = sorted(set(raw["methods"]) - set(METHODS))
            if unknown:
                errors["matching.methods"] = [f"unknown: {', '.join(unknown)}"]
            out["methods"] = {k: bool(v) for k, v in raw["methods"].items() if k in METHODS}
    for name in ("review_candidates", "review_unmatched", "reference_unmatched"):
        if name in raw and raw[name] is not None:
            if not isinstance(raw[name], bool):
                errors[f"matching.{name}"] = ["true or false"]
            else:
                out[name] = raw[name]
    if errors:
        raise ValidationFailed(errors)
    return out


# --- resolving --------------------------------------------------------------------------------------------------


def _norm_isrc(value: str | None) -> str | None:
    from sonara.services.collections.keys import norm_isrc

    return norm_isrc(value) if value else None


def _norm_mbid(value: str | None) -> str | None:
    from sonara.services.collections.keys import norm_uuid

    return norm_uuid(value) if value else None


def _checksum(value: str | None) -> bytes | None:
    """The sha256 a source reported for the file (``sha256:<hex>``), as stored in ``audio_files.content_hash``."""
    if not value:
        return None
    algorithm, _, digest = value.partition(":")
    if algorithm.strip().lower() != "sha256" or len(digest.strip()) != 64:
        return None
    try:
        return bytes.fromhex(digest.strip())
    except ValueError:
        return None


def record_versions(title: str | None, derivative: frozenset[str]) -> frozenset[str]:
    """The §48 versions a title names that make it another recording (live, cover, nightcore, remix…)."""
    from sonara.services.versions.detect import parse

    return frozenset(parse(title).slugs) & derivative if title else frozenset()


def _candidate_out(found: Any) -> dict[str, Any]:
    return {"track_id": str(found.track_id), "state": found.state, "confidence": round(float(found.confidence), 3),
            "method": found.method}  # fmt: skip


def _method(found_method: str) -> str:
    if found_method in METHOD_OF:
        return METHOD_OF[found_method]
    return "provider_id" if found_method.endswith("_id") else "metadata"


def _existing(db: Session, source: MigrationSource, keys: list[str], source_user_id: str
              ) -> dict[str, MigrationSourceMapping]:  # fmt: skip
    """Mappings of these records: the source user's own, else the library-level one (a server's track ids are the
    same for every account on it)."""
    found = mappings.get_many(db, source.id, "track", keys, source_user_id=source_user_id)
    if source_user_id:
        rest = [k for k in keys if k not in found]
        if rest:
            for key, row in mappings.get_many(db, source.id, "track", rest).items():
                found[key] = row
    return found


def _tracks_exist(db: Session, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Track]:
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    return {t.id: t for t in db.scalars(select(Track).where(in_values(Track.id, wanted))).unique()}


def _by_path(db: Session, source: MigrationSource, records: dict[str, TrackRecord]
             ) -> tuple[dict[str, uuid.UUID], str | None]:  # fmt: skip
    """Exact matches by the source's paths (through MA's path mappings) → ``audio_files``."""
    from sonara.services.migrate import paths

    wanted = {key: r.path for key, r in records.items() if r.path}
    if not wanted:
        return {}, None
    try:
        mapped = paths.map_many(db, source, list(dict.fromkeys(wanted.values())))
    except NotSupported as exc:
        return {}, exc.message
    pairs: dict[tuple[uuid.UUID, str], list[str]] = defaultdict(list)
    for key, path in wanted.items():
        target = mapped.get(path)
        if target is not None:
            pairs[(target.library_root_id, target.relative_path)].append(key)
    out: dict[str, uuid.UUID] = {}
    items = list(pairs)
    for start in range(0, len(items), 500):
        chunk = items[start : start + 500]
        for root_id, rel, track_id in db.execute(
            select(AudioFile.library_root_id, AudioFile.relative_path, AudioFile.track_id).where(
                tuple_(AudioFile.library_root_id, AudioFile.relative_path).in_(chunk),
                AudioFile.track_id.is_not(None))):  # fmt: skip
            for key in pairs.get((root_id, rel), ()):
                if track_id is not None:
                    out[key] = track_id
    return out, None


def _by_checksum(
    db: Session, records: dict[str, TrackRecord], *, vault: bool = False
) -> dict[str, uuid.UUID]:
    """Exact matches by the file's SHA-256 → ``audio_files.content_hash``; with ``vault`` also the SHA-256 Sonara
    Vault recorded when it backed the live file up (``vault_protected_assets``)."""
    wanted: dict[bytes, list[str]] = defaultdict(list)
    for key, record in records.items():
        digest = _checksum(record.checksum)
        if digest is not None:
            wanted[digest].append(key)
    out: dict[str, uuid.UUID] = {}
    digests = list(wanted)
    for start in range(0, len(digests), 1000):
        rows = db.execute(select(AudioFile.content_hash, AudioFile.track_id).where(
            in_values(AudioFile.content_hash, digests[start : start + 1000]), AudioFile.track_id.is_not(None))
            .order_by(AudioFile.track_id))  # fmt: skip
        for digest, track_id in rows:
            for key in wanted.get(bytes(digest or b""), ()):
                if track_id is not None:
                    out.setdefault(key, track_id)
    if vault:
        from sonara.models import VaultProtectedAsset

        rest = [d for d in digests if any(k not in out for k in wanted[d])]
        for start in range(0, len(rest), 1000):
            rows = db.execute(select(VaultProtectedAsset.plaintext_sha256, AudioFile.track_id)
                              .join(AudioFile, AudioFile.id == VaultProtectedAsset.asset_id)
                              .where(VaultProtectedAsset.asset_type == "audio",
                                     in_values(VaultProtectedAsset.plaintext_sha256, rest[start : start + 1000]),
                                     AudioFile.track_id.is_not(None))
                              .order_by(AudioFile.track_id))  # fmt: skip
            for digest, track_id in rows:
                for key in wanted.get(bytes(digest or b""), ()):
                    if track_id is not None:
                        out.setdefault(key, track_id)
    return out


def _by_fingerprint(db: Session, records: dict[str, TrackRecord]) -> dict[str, tuple[uuid.UUID, float]]:
    """Fingerprints Sonara already has for a file with this checksum (never fingerprints anything: §54.52)."""
    wanted: dict[bytes, list[str]] = defaultdict(list)
    for key, record in records.items():
        digest = _checksum(record.checksum)
        if digest is not None:
            wanted[digest].append(key)
    out: dict[str, tuple[uuid.UUID, float]] = {}
    digests = list(wanted)
    for start in range(0, len(digests), 1000):
        rows = db.execute(select(RecordingFingerprint.file_sha256, RecordingFingerprint.track_id,
                                 RecordingFingerprint.confidence).where(
            in_values(RecordingFingerprint.file_sha256, digests[start : start + 1000]),
            RecordingFingerprint.track_id.is_not(None)))  # fmt: skip
        for digest, track_id, confidence in rows:
            for key in wanted.get(bytes(digest), ()):
                if track_id is not None and (key not in out or out[key][1] < float(confidence)):
                    out[key] = (track_id, float(confidence))
    return out


def _expected(index: int, record: TrackRecord, opts: MatchOptions, derivative: frozenset[str]) -> Any:
    from sonara.services.collections.matching import Expected

    identifiers = opts.on("identifiers")
    isrc = _norm_isrc(record.isrc) if identifiers else None
    mbid = (
        (record.musicbrainz_recording_id or record.provider_ids.get("musicbrainz")) if identifiers else None
    )
    providers = tuple((p, str(record.provider_ids[p])[:200]) for p in GLOBAL_PROVIDERS
                      if identifiers and record.provider_ids.get(p))  # fmt: skip
    return Expected(identity_key=f"mig:{index}", title=record.title or "", artists=tuple(record.artists[:5]),
                    length_ms=record.duration_ms, isrcs=(isrc,) if isrc else (),
                    musicbrainz_recording_id=_norm_mbid(mbid), album_title=record.album, provider_ids=providers,
                    versions=record_versions(record.title, derivative))  # fmt: skip


def _pick_verified(found: list[Any], tracks: dict[uuid.UUID, Track], record: TrackRecord) -> Any:
    """Several tracks verified by identifiers (the same recording on an album and a compilation): the one on the
    record's album, then an available one, then the oldest id (stable across runs)."""
    from sonara.services.library.text import search_key

    album = search_key(record.album) if record.album else ""

    def rank(f: Any) -> tuple[int, int, str]:
        track = tracks.get(f.track_id)
        same_album = bool(
            album and track is not None and track.album is not None and search_key(track.album.title) == album
        )
        available = bool(track is not None and track.available)
        return (0 if same_album else 1, 0 if available else 1, str(f.track_id))

    return min(found, key=rank)


def _from_matcher(found: list[Any], record: TrackRecord, tracks: dict[uuid.UUID, Track],
                  fingerprint: tuple[uuid.UUID, float] | None, opts: MatchOptions,
                  unscored: bool) -> tuple[str, uuid.UUID | None, float | None, str | None, str | None]:  # fmt: skip
    """``(state, track, confidence, method, reason)`` from the Collections matcher's findings for one record."""
    verified = [f for f in found if f.state == "verified"]
    conflicts = [f for f in found if f.state == "conflicting"]
    if verified:
        best = _pick_verified(verified, tracks, record)
        return "verified", best.track_id, 1.0, _method(best.method), None
    if conflicts:
        versions = sorted({v for f in conflicts for v in (f.evidence or {}).get("versions", [])})
        expected = sorted({v for f in conflicts for v in (f.evidence or {}).get("expected_versions", [])})
        what = ", ".join(versions) or "the original"
        wanted = ", ".join(expected) or "the original"
        return (
            "conflicting",
            None,
            0.5,
            _method(conflicts[0].method),
            f"Its identifier belongs to another version in the library ({what}, not {wanted}).",
        )
    if fingerprint is not None and opts.on("fingerprint"):
        track_id, confidence = fingerprint
        if confidence >= VERIFIED_FINGERPRINT:
            return "verified", track_id, round(confidence, 3), "fingerprint", None
    scored = [f for f in found if f.state in ("high_confidence", "review", "possible")]
    if scored:
        best = scored[0]
        if best.state == "high_confidence":
            rivals = [f for f in scored[1:] if f.track_id != best.track_id and f.state == "high_confidence"
                      and best.confidence - f.confidence <= NEAR_TIE]  # fmt: skip
            if rivals:
                return (
                    "review",
                    None,
                    float(best.confidence),
                    "metadata",
                    "Two recordings in the library are equally close.",
                )
            return "high", best.track_id, float(best.confidence), "metadata", None
        if best.state == "review":
            return (
                "review",
                None,
                float(best.confidence),
                "metadata",
                "A close match that nothing corroborates.",
            )
        return "possible", None, float(best.confidence), "metadata", None
    if fingerprint is not None and opts.on("fingerprint"):
        return "possible", None, round(fingerprint[1], 3), "fingerprint", None
    if unscored:
        return "unmatched", None, None, None, "Not compared with the library in this batch."
    if not opts.on("metadata") and not (
        record.isrc or record.musicbrainz_recording_id or record.provider_ids
    ):
        return "unmatched", None, None, None, "Matching by title and artist is off in this plan."
    return "unmatched", None, None, None, None


def resolve(db: Session, source: MigrationSource | None, records: Sequence[TrackRecord], *,
            source_user_id: str = "", job: MigrationJob | None = None, write_mappings: bool = True,
            references: bool = False, options: MatchOptions | None = None) -> list[Resolution]:  # fmt: skip
    """Resolve track records (see the module docstring); one :class:`Resolution` per record, in order. Records are
    matched in batches of :data:`BATCH` so nothing goes unscored. ``references`` keeps what isn't in the library as
    a reference recording (version-aware ``external_recordings``) in the mapping and the result; ``options`` default
    to the job's plan. ``source=None`` matches without a Migration source: nothing is read from or written to
    mappings, paths aren't mapped, no references are kept (``write_mappings`` and ``references`` are ignored)."""
    if source is None:
        write_mappings = references = False
    if options is None:
        plan = db.get(MigrationPlan, job.plan_id) if job is not None and job.plan_id else None
        options = match_options(db, plan)
    out: list[Resolution] = []
    items = list(records)
    for start in range(0, len(items), BATCH):
        out.extend(_resolve_batch(db, source, items[start : start + BATCH], source_user_id=source_user_id, job=job,
                                  write_mappings=write_mappings, references=references, opts=options))  # fmt: skip
    return out


def _resolve_batch(db: Session, source: MigrationSource | None, records: list[TrackRecord], *, source_user_id: str,
                   job: MigrationJob | None, write_mappings: bool, references: bool,
                   opts: MatchOptions) -> list[Resolution]:  # fmt: skip
    from sonara.services.collections import matching as cmatch
    from sonara.services.matching import Thresholds

    keys: list[str] = []
    unique: dict[str, TrackRecord] = {}
    for record in records:
        try:
            key = source_key(record.source_id)
        except ValueError:
            key = ""
        keys.append(key)
        if key and key not in unique:
            unique[key] = record
    results: dict[str, Resolution] = {}
    existing = _existing(db, source, list(unique), source_user_id) if unique and source is not None else {}
    hashes = {key: mappings.source_hash(record) for key, record in unique.items()}
    dest_tracks = _tracks_exist(
        db, [m.dest_id for m in existing.values() if m.dest_type == "track" and m.dest_id]
    )
    pending: dict[str, TrackRecord] = {}
    for key, record in unique.items():
        m = existing.get(key)
        if m is not None and m.decision is not None:
            results[key] = _decided(m, dest_tracks)
            continue
        if (m is not None and m.state in USABLE and m.dest_type == "track" and m.dest_id in dest_tracks
                and m.source_hash == hashes[key]):  # fmt: skip
            results[key] = Resolution(key, m.state, m.dest_id, m.external_recording_id,
                                      float(m.confidence) if m.confidence is not None else None, m.method, m.id)  # fmt: skip
            continue
        pending[key] = record
    note: str | None = None
    if pending and opts.on("path") and source is not None:
        by_path, note = _by_path(db, source, pending)
        for key, track_id in by_path.items():
            results[key] = Resolution(key, "exact", track_id, confidence=1.0, method="path")
            pending.pop(key)
    if pending and opts.on("checksum"):
        for key, track_id in _by_checksum(db, pending, vault=source is None).items():
            results[key] = Resolution(key, "exact", track_id, confidence=1.0, method="checksum")
            pending.pop(key)
    if pending:
        fingerprints = _by_fingerprint(db, pending) if opts.on("fingerprint") else {}
        derivative = frozenset(cmatch._derivative_slugs(db))
        index_of: dict[str, str] = {}
        expected = []
        for number, (key, record) in enumerate(pending.items()):
            item = _expected(number, record, opts, derivative)
            index_of[item.identity_key] = key
            expected.append(item)
        unscored: set[str] = set()
        found = cmatch.find(db, expected, library=opts.on("metadata"),
                            thresholds=Thresholds(auto=opts.auto_threshold, review=opts.review_threshold),
                            identifier_veto=True, unscored=unscored)  # fmt: skip
        tracks = _tracks_exist(db, {f.track_id for matches in found.values() for f in matches})
        for identity, key in index_of.items():
            matches = [f for f in found.get(identity, []) if f.state != "rejected"]
            state, found_track, confidence, method, reason = _from_matcher(
                matches, pending[key], tracks, fingerprints.get(key), opts, identity in unscored
            )
            resolution = Resolution(key, state, found_track, confidence=confidence, method=method, reason=reason,
                                    candidates=[_candidate_out(f) for f in matches[:CANDIDATES_KEPT]])  # fmt: skip
            if state == "unmatched" and reason is None and note and pending[key].path:
                resolution.reason = note
            results[key] = resolution
    # an undecided mapping keeps the reference it had (upsert_many overwrites what it's given)
    for key, resolution in results.items():
        m = existing.get(key)
        if m is not None and resolution.external_recording_id is None:
            resolution.external_recording_id = m.external_recording_id
        if m is not None and resolution.mapping_id is None:
            resolution.mapping_id = m.id
    if references:
        _keep_references(db, unique, results)
    if write_mappings and results and source is not None:
        _write(db, source, unique, results, hashes, existing, source_user_id=source_user_id, job=job)
    out: list[Resolution] = []
    for key in keys:
        if not key:
            out.append(Resolution("", "unmatched", reason="The source gave this recording no id."))
            continue
        r = results[key]
        out.append(Resolution(r.source_key, r.state, r.track_id, r.external_recording_id, r.confidence, r.method,
                              r.mapping_id, r.reason, list(r.candidates)))  # fmt: skip
    return out


def _decided(m: MigrationSourceMapping, tracks: dict[uuid.UUID, Track]) -> Resolution:
    """A person decided this mapping: it stays as they said on every run."""
    confidence = float(m.confidence) if m.confidence is not None else None
    if m.decision == "confirmed":
        if m.dest_type == "track" and m.dest_id is not None:
            if m.dest_id in tracks:
                return Resolution(m.source_entity_id, "verified", m.dest_id, m.external_recording_id, confidence,
                                  m.method or "manual", m.id)  # fmt: skip
            return Resolution(m.source_entity_id, "unmatched", None, m.external_recording_id, None, "manual", m.id,
                              "The confirmed recording is no longer in the library.")  # fmt: skip
        return Resolution(m.source_entity_id, "unmatched", None, m.external_recording_id, confidence, "manual", m.id,
                          "Confirmed as a recording that isn't in the library.")  # fmt: skip
    if m.decision == "skip":
        return Resolution(m.source_entity_id, "skipped", None, m.external_recording_id, None, m.method, m.id,
                          "Skipped by a person.")  # fmt: skip
    if m.decision == "rejected":
        return Resolution(m.source_entity_id, "rejected", None, m.external_recording_id, None, m.method, m.id,
                          "A person rejected the match.")  # fmt: skip
    return Resolution(m.source_entity_id, "unmatched", None, m.external_recording_id, None, m.method, m.id,
                      "Kept separate by a person.")  # fmt: skip


def _keep_references(db: Session, records: dict[str, TrackRecord], results: dict[str, Resolution]) -> None:
    from sonara.services.migrate.references import reference_recording

    for key, resolution in results.items():
        if (
            resolution.usable()
            or resolution.external_recording_id is not None
            or resolution.state == "skipped"
        ):
            continue
        record = records.get(key)
        if record is not None and (record.title or "").strip():
            resolution.external_recording_id = reference_recording(db, record)


def _details(record: TrackRecord, resolution: Resolution) -> dict[str, Any]:
    """A small snapshot for the mapping (what the source called it; never a path)."""
    out: dict[str, Any] = {"title": (record.title or "")[:200], "artists": [a[:120] for a in record.artists[:5]],
                           "album": (record.album or "")[:200] or None}  # fmt: skip
    if resolution.candidates:
        out["candidates"] = resolution.candidates
    if resolution.reason:
        out["reason"] = resolution.reason[:300]
    return out


def _write(db: Session, source: MigrationSource, records: dict[str, TrackRecord], results: dict[str, Resolution],
           hashes: dict[str, str], existing: dict[str, MigrationSourceMapping], *, source_user_id: str,
           job: MigrationJob | None) -> None:  # fmt: skip
    writes = []
    for key, r in results.items():
        record = records[key]
        m = existing.get(key)
        # a library-level mapping a source user's records found stays where it is (it's refreshed there)
        scope = m.source_user_id if m is not None else source_user_id
        writes.append(mappings.MappingWrite(
            entity_type="track", source_entity_id=key, source_user_id=scope,
            dest_type="track" if r.track_id else None, dest_id=r.track_id,
            external_recording_id=r.external_recording_id, state=r.state, confidence=r.confidence,
            method=r.method, source_hash=hashes[key], details=_details(record, r)))  # fmt: skip
    ids = mappings.upsert_many(db, source.id, writes, job_id=job.id if job is not None else None)
    for w in writes:
        results[w.source_entity_id].mapping_id = ids.get(w.key(), results[w.source_entity_id].mapping_id)
    links = []
    for key, r in results.items():
        if r.track_id is None or r.state not in ("exact", "verified"):
            continue
        for provider in GLOBAL_PROVIDERS:
            value = records[key].provider_ids.get(provider)
            if value:
                links.append({"provider": provider, "external_id": str(value)[:200], "track_id": r.track_id,
                              "source": EXTERNAL_ID_SOURCE})  # fmt: skip
    if links:
        created = db.execute(insert(TrackExternalId).values(links).on_conflict_do_nothing()
                             .returning(TrackExternalId.provider, TrackExternalId.external_id)).all()  # fmt: skip
        if created and job is not None:
            journal.record_many(db, job, "created", "track_external_ids",
                                [f"{row.provider}:{row.external_id}" for row in created])  # fmt: skip


# --- preview ----------------------------------------------------------------------------------------------------


ESTIMATE_CHUNK = 500


def estimate(db: Session, source: MigrationSource, records: Sequence[TrackRecord], *,
             budget_s: float = 10.0, options: MatchOptions | None = None) -> dict[str, int]:  # fmt: skip
    """Expected counts per state for a preview, without writing anything (MX44): ``{exact, verified, candidate,
    unmatched, conflicting, sampled}``. Works through the records in chunks until ``budget_s`` runs out: ``sampled``
    says how many were looked at (all of them when it equals the number given)."""
    started = time.monotonic()
    counts = {"exact": 0, "verified": 0, "candidate": 0, "unmatched": 0, "conflicting": 0, "sampled": 0}
    items = list(records)
    opts = options or match_options(db, None)
    for start in range(0, len(items), ESTIMATE_CHUNK):
        if start and time.monotonic() - started > budget_s:
            break
        chunk = items[start : start + ESTIMATE_CHUNK]
        for r in resolve(db, source, chunk, write_mappings=False, options=opts):
            counts[_bucket(r.state)] += 1
        counts["sampled"] += len(chunk)
    return counts


def _bucket(state: str) -> str:
    if state in ("exact", "verified", "conflicting"):
        return state
    if state in ("high", "possible", "review"):
        return "candidate"
    return "unmatched"


# --- corrections (§54.14) -----------------------------------------------------------------------------------------


def can_correct(user: User, source: MigrationSource) -> bool:
    """The owner of a personal source, or someone with ``migration.manage``."""
    if user.has_permission("migration.manage"):
        return True
    return source.scope == "personal" and source.owner_id == user.id and user.has_permission("migration.use")


def correct(db: Session, mapping: MigrationSourceMapping, *, dest_type: str, dest_id: uuid.UUID,
            by: User) -> MigrationSourceMapping:  # fmt: skip
    """A person's correction (§54.14): re-point the mapping (sticky) and, where safe, what the job created from it.

    A track mapping takes ``dest_type`` ``track`` (a library recording) or ``external_recording`` (a recording that
    isn't in the library); album and artist mappings take ``album``/``artist``. What migration jobs of this source
    wrote from the old match moves along (playlist slots, favorites, ratings, imported history and play counts) only
    when nothing else of the source maps to the old recording, so a correction never moves rows that belong to another
    item; rows that would collide (the new recording already a favorite) stay as they are."""
    from sonara.services import audit

    source = db.get(MigrationSource, mapping.source_id)
    if source is None:
        raise NotFound("Migration source not found.")
    if not can_correct(by, source):
        raise Forbidden("Only the source's owner or a migration administrator can correct its matches.")
    allowed = {"track": ("track", "external_recording"), "album": ("album",), "artist": ("artist",)}
    if dest_type not in allowed.get(mapping.entity_type, ()):
        raise ValidationFailed(
            {"dest_type": [f"one of {', '.join(allowed.get(mapping.entity_type, ())) or 'nothing'}"]}
        )
    model = {"track": Track, "external_recording": ExternalRecording, "album": Album, "artist": Artist}[
        dest_type
    ]
    if db.get(model, dest_id) is None:
        raise NotFound("That item doesn't exist.")
    old_track = mapping.dest_id if mapping.dest_type == "track" else None
    old_reference = mapping.external_recording_id
    if dest_type == "external_recording":
        mappings.decide(db, mapping, "confirmed", by=by, external_recording_id=dest_id, note="corrected")
        mapping.dest_type, mapping.dest_id = None, None
    else:
        mappings.decide(
            db, mapping, "confirmed", by=by, dest_type=dest_type, dest_id=dest_id, note="corrected"
        )
    moved: dict[str, int] = {}
    if mapping.entity_type == "track" and dest_type == "track" and dest_id != old_track:
        moved = _repoint(db, source, mapping, old_track, old_reference, dest_id)
    db.flush()
    audit.record(db, "migration.mapping_corrected", actor=by, target_type="migration_source_mapping",
                 target_id=str(mapping.id), details={"entity_type": mapping.entity_type, "dest_type": dest_type,
                                                     "dest_id": str(dest_id), "moved": moved})  # fmt: skip
    db.flush()  # sessions don't autoflush: the audit entry is visible to the rest of the request
    return mapping


_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def _created_by_source(db: Session, source_id: uuid.UUID, table: str) -> list[str]:
    """Journal keys of rows migration jobs of this source created in ``table`` (not rolled back)."""
    return list(db.scalars(
        select(MigrationJournalEntry.target_id).join(MigrationJob, MigrationJob.id == MigrationJournalEntry.job_id)
        .where(MigrationJob.source_id == source_id, MigrationJournalEntry.target_table == table,
               MigrationJournalEntry.op == "created", MigrationJournalEntry.reverted_at.is_(None))))  # fmt: skip


def _uuids(key: str) -> list[uuid.UUID]:
    """The UUIDs in a journal key (a row id, or a composite key such as ``user:track``)."""
    return [uuid.UUID(m) for m in _UUID.findall(key)]


def _only_mapping(db: Session, source_id: uuid.UUID, mapping_id: uuid.UUID, *, track: uuid.UUID | None,
                  reference: uuid.UUID | None) -> bool:  # fmt: skip
    """Whether no other track mapping of the source points at this track (or reference)."""
    conditions = []
    if track is not None:
        conditions.append(
            and_(MigrationSourceMapping.dest_type == "track", MigrationSourceMapping.dest_id == track)
        )
    if reference is not None:
        conditions.append(MigrationSourceMapping.external_recording_id == reference)
    if not conditions:
        return False
    other = db.scalar(select(MigrationSourceMapping.id).where(
        MigrationSourceMapping.source_id == source_id, MigrationSourceMapping.entity_type == "track",
        MigrationSourceMapping.id != mapping_id, or_(*conditions)).limit(1))  # fmt: skip
    return other is None


def _repoint(db: Session, source: MigrationSource, mapping: MigrationSourceMapping, old_track: uuid.UUID | None,
             old_reference: uuid.UUID | None, new_track: uuid.UUID) -> dict[str, int]:  # fmt: skip
    """Move what this source's jobs wrote from the old match to the corrected recording (see :func:`correct`)."""
    from sonara.services import privacy

    track_ok = old_track is not None and _only_mapping(
        db, source.id, mapping.id, track=old_track, reference=None
    )
    ref_ok = old_reference is not None and _only_mapping(
        db, source.id, mapping.id, track=None, reference=old_reference
    )
    moved: dict[str, int] = {}
    if not (track_ok or ref_ok):
        return moved

    def old(column_track: Any, column_ref: Any) -> Any:
        parts = []
        if track_ok:
            parts.append(column_track == old_track)
        if ref_ok:
            parts.append(and_(column_track.is_(None), column_ref == old_reference))
        return or_(*parts)

    entry_ids = [u for key in _created_by_source(db, source.id, "playlist_entries") for u in _uuids(key)[:1]]
    moved["playlist_entries"] = 0
    for start in range(0, len(entry_ids), 1000):
        rows = db.execute(update(PlaylistEntry).where(
            in_values(PlaylistEntry.id, entry_ids[start : start + 1000]),
            old(PlaylistEntry.track_id, PlaylistEntry.external_recording_id)).values(track_id=new_track)
            .returning(PlaylistEntry.id).execution_options(synchronize_session=False)).all()  # fmt: skip
        moved["playlist_entries"] += len(rows)
    users: set[uuid.UUID] = set()
    events = db.execute(update(ListeningEvent).where(
        ListeningEvent.migration_source_id == source.id,
        old(ListeningEvent.track_id, ListeningEvent.external_recording_id)).values(track_id=new_track)
        .returning(ListeningEvent.user_id, ListeningEvent.started_at)
        .execution_options(synchronize_session=False)).all()  # fmt: skip
    moved["listening_events"] = len(events)
    users |= {row.user_id for row in events}
    from sonara.services.timemachine import aggregates as timemachine_aggregates
    from sonara.services.timemachine import sealing

    played: dict[uuid.UUID, list[Any]] = {}
    for row in events:
        played.setdefault(row.user_id, []).append(row.started_at)
    for person, instants in played.items():  # Phase 41: Time Machine rebuilds these months
        timemachine_aggregates.invalidate_at(db, person, instants)
    for was in (f"t:{old_track}" if track_ok else None, f"x:{old_reference}" if ref_ok else None):
        if was is not None:  # Phase 43: this source's plays that are only left in sums
            users |= sealing.renamed(db, was, f"t:{new_track}", source_key=str(source.id))
    stats = db.execute(update(ImportedPlayStatistic).where(
        ImportedPlayStatistic.source_id == source.id,
        old(ImportedPlayStatistic.track_id, ImportedPlayStatistic.external_recording_id)).values(track_id=new_track)
        .returning(ImportedPlayStatistic.user_id).execution_options(synchronize_session=False)).all()  # fmt: skip
    moved["imported_play_statistics"] = len(stats)
    users |= {row.user_id for row in stats}
    if track_ok and old_track is not None:
        moved["favorites"] = _move_keyed(db, source.id, "favorites", old_track, new_track)
        moved["user_ratings"] = _move_keyed(db, source.id, "user_ratings", old_track, new_track)
    for user_id in users:
        privacy.rebuild_track_statistics(db, user_id, [t for t in (old_track, new_track) if t is not None])
    return moved


def _move_keyed(
    db: Session, source_id: uuid.UUID, table: str, old_track: uuid.UUID, new_track: uuid.UUID
) -> int:
    """Favorites and ratings this source's jobs created on the old recording, moved to the new one unless the person
    already has it (then the old row stays: never two favorites of one recording, never a rating overwritten)."""
    moved = 0
    for key in _created_by_source(db, source_id, table):
        ids = _uuids(key)
        if old_track not in ids or len(ids) != 2:
            continue
        user_id = ids[0] if ids[1] == old_track else ids[1]
        if table == "favorites":
            had = db.get(Favorite, (user_id, "track", old_track))
            taken = db.get(Favorite, (user_id, "track", new_track))
            if had is None or taken is not None:
                continue
            db.execute(update(Favorite).where(Favorite.user_id == user_id, Favorite.entity_type == "track",
                                              Favorite.entity_id == old_track).values(entity_id=new_track))  # fmt: skip
        else:
            rated = db.get(UserRating, (user_id, old_track))
            taken_rating = db.get(UserRating, (user_id, new_track))
            if rated is None or taken_rating is not None:
                continue
            db.execute(update(UserRating).where(UserRating.user_id == user_id, UserRating.track_id == old_track)
                       .values(track_id=new_track))  # fmt: skip
        moved += 1
    return moved


# --- albums and artists (§54.17) ------------------------------------------------------------------------------------


def album_key(record: TrackRecord) -> str | None:
    """How a source's album is known in mappings: its own id, else its MusicBrainz release, else its name."""
    from sonara.services.library.text import search_key

    own = record.extra.get("album_id") if isinstance(record.extra, dict) else None
    if own:
        return f"id:{str(own)[:400]}"
    if record.musicbrainz_release_id and (mbid := _norm_mbid(record.musicbrainz_release_id)):
        return f"mbrel:{mbid}"
    if record.album:
        artist = record.album_artist or (record.artists[0] if record.artists else "")
        return f"name:{search_key(artist)[:150]}|{search_key(record.album)[:300]}"
    return None


def is_various(name: str | None) -> bool:
    from sonara.services.library.text import fold

    return bool(name) and fold(name or "").strip(" .") in VARIOUS


def artist_keys(record: TrackRecord) -> list[tuple[str, str, str | None]]:
    """``(key, name, mbid)`` for every credited artist of a record (multiple and featured artists each), never
    Various Artists (a compilation's placeholder is no one to map)."""
    from sonara.services.library.text import fold

    ids = record.extra.get("artist_ids") if isinstance(record.extra, dict) else None
    out: list[tuple[str, str, str | None]] = []
    seen: set[str] = set()
    names = [a for a in record.artists if a and a.strip()][:10]
    for index, name in enumerate(names):
        if is_various(name):
            continue
        mbid = None
        if len(record.musicbrainz_artist_ids) == len(names):
            mbid = _norm_mbid(record.musicbrainz_artist_ids[index])
        own = ids[index] if isinstance(ids, list) and len(ids) == len(names) and ids[index] else None
        key = f"id:{str(own)[:400]}" if own else (f"mbart:{mbid}" if mbid else f"name:{fold(name)[:400]}")
        if key not in seen:
            seen.add(key)
            out.append((key, name, mbid))
    return out


def map_albums_and_artists(db: Session, source: MigrationSource, pairs: list[tuple[TrackRecord, Resolution]], *,
                           job: MigrationJob | None, opts: MatchOptions) -> dict[str, int]:  # fmt: skip
    """Mappings for the albums and artists of a batch. Albums follow their matched recordings (several Sonara albums
    for one source album: ``conflicting``, a ``conflicting_edition`` review); artists by MusicBrainz id, else by name
    when exactly one library artist carries it or the matched recordings credit one of the same-named artists; two
    same-named artists and nothing to tell them apart → ``review`` (``ambiguous_artist``). Nothing is created."""
    from sonara.services.library.text import fold

    counts = {"albums": 0, "artists": 0, "review": 0}
    track_ids = [r.track_id for _, r in pairs if r.usable() and r.track_id]
    track_album: dict[uuid.UUID, uuid.UUID | None] = {}
    track_artists: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    if track_ids:
        for tid, album_id in db.execute(
            select(Track.id, Track.album_id).where(in_values(Track.id, track_ids))
        ):
            track_album[tid] = album_id
        for tid, artist_id in db.execute(select(TrackArtist.track_id, TrackArtist.artist_id)
                                         .where(in_values(TrackArtist.track_id, track_ids))):  # fmt: skip
            track_artists[tid].add(artist_id)
    # albums
    album_votes: dict[str, Counter[uuid.UUID]] = defaultdict(Counter)
    album_name: dict[str, str] = {}
    for record, r in pairs:
        key = album_key(record)
        if key is None:
            continue
        album_name.setdefault(key, (record.album or "")[:200])
        if r.usable() and r.track_id and track_album.get(r.track_id):
            album_votes[key][track_album[r.track_id]] += 1  # type: ignore[index]
        else:
            album_votes.setdefault(key, Counter())
    writes: list[mappings.MappingWrite] = []
    album_reviews: list[tuple[str, list[str]]] = []
    for key, votes in album_votes.items():
        if not votes:
            writes.append(
                mappings.MappingWrite("album", key, state="unmatched", details={"title": album_name[key]})
            )
            continue
        ranked = votes.most_common()
        dest, count = ranked[0]
        if len(ranked) > 1:
            writes.append(mappings.MappingWrite("album", key, dest_type="album", dest_id=dest, state="conflicting",
                                                confidence=round(count / sum(votes.values()), 3), method="mapping",
                                                details={"title": album_name[key],
                                                         "albums": [str(a) for a, _ in ranked[:5]]}))  # fmt: skip
            album_reviews.append((key, [str(a) for a, _ in ranked[:5]]))
        else:
            writes.append(mappings.MappingWrite("album", key, dest_type="album", dest_id=dest, state="verified"
                                                if key.startswith("mbrel:") else "high", confidence=1.0,
                                                method="mbid" if key.startswith("mbrel:") else "mapping",
                                                details={"title": album_name[key]}))  # fmt: skip
    # artists
    wanted: dict[str, tuple[str, str | None, set[uuid.UUID]]] = {}
    for record, r in pairs:
        credited = track_artists.get(r.track_id, set()) if r.usable() and r.track_id else set()
        for key, name, mbid in artist_keys(record):
            prev = wanted.get(key)
            wanted[key] = (name, mbid, (prev[2] if prev else set()) | credited)
    mbids = sorted({uuid.UUID(m) for _, m, _ in wanted.values() if m}, key=str)
    by_mbid: dict[uuid.UUID | None, uuid.UUID] = {}
    if mbids:
        for artist_mbid, artist_id in db.execute(
            select(Artist.musicbrainz_id, Artist.id).where(in_values(Artist.musicbrainz_id, mbids))
        ):
            by_mbid[artist_mbid] = artist_id
    folded = sorted({fold(name) for name, _, _ in wanted.values()})
    by_name: dict[str, set[uuid.UUID]] = defaultdict(set)
    if folded:
        for norm, artist_id in db.execute(
            select(Artist.name_normalized, Artist.id).where(in_values(Artist.name_normalized, folded))
        ):
            by_name[norm].add(artist_id)
        for norm, artist_id in db.execute(select(ArtistAlias.name_normalized, ArtistAlias.artist_id)
                                          .where(in_values(ArtistAlias.name_normalized, folded))):  # fmt: skip
            by_name[norm].add(artist_id)
    artist_reviews: list[tuple[str, str, list[str]]] = []
    for key, (name, mbid, credited) in wanted.items():
        details = {"name": name[:200]}
        if mbid and uuid.UUID(mbid) in by_mbid:
            writes.append(mappings.MappingWrite("artist", key, dest_type="artist", dest_id=by_mbid[uuid.UUID(mbid)],
                                                state="verified", confidence=1.0, method="mbid", details=details))  # fmt: skip
            continue
        same = by_name.get(fold(name), set())
        if mbid:
            # an identified artist never takes a same-named one that has another identifier
            same = {a for a in same if a not in by_mbid.values()}
        corroborated = same & credited
        if len(corroborated) == 1:
            writes.append(mappings.MappingWrite("artist", key, dest_type="artist", dest_id=next(iter(corroborated)),
                                                state="high", confidence=0.95, method="metadata", details=details))  # fmt: skip
        elif len(same) == 1 and not mbid:
            # one library artist by that name and nothing saying otherwise (never a same-named artist that has
            # another identifier: that one is someone else)
            writes.append(mappings.MappingWrite("artist", key, dest_type="artist", dest_id=next(iter(same)),
                                                state="high", confidence=0.9, method="metadata", details=details))  # fmt: skip
        elif len(same) > 1:
            candidates = sorted(str(a) for a in same)[:CANDIDATES_KEPT]
            writes.append(mappings.MappingWrite("artist", key, state="review", method="metadata",
                                                details={**details, "candidates": candidates}))  # fmt: skip
            artist_reviews.append((key, name, candidates))
        else:
            writes.append(mappings.MappingWrite("artist", key, state="unmatched", details=details))
    if writes:
        existing_artists = mappings.get_many(
            db, source.id, "artist", [w.source_entity_id for w in writes if w.entity_type == "artist"]
        )
        existing_albums = mappings.get_many(
            db, source.id, "album", [w.source_entity_id for w in writes if w.entity_type == "album"]
        )
        ids = mappings.upsert_many(db, source.id, writes, job_id=job.id if job is not None else None)
        counts["albums"] = sum(1 for w in writes if w.entity_type == "album")
        counts["artists"] = sum(1 for w in writes if w.entity_type == "artist")
        if opts.review_candidates:
            album_views = _album_choices(db, {uuid.UUID(a) for _, albums in album_reviews for a in albums})
            for key, albums in album_reviews:
                if mappings.settled(existing_albums.get(key)):
                    continue
                choices = [album_views[uuid.UUID(a)] for a in albums if uuid.UUID(a) in album_views]
                # confirm keeps the album most of the matched recordings are on (the mapping's destination)
                reviews.add(db, job=job, source_id=source.id, owner_id=_owner(source, job), kind="conflicting_edition",
                            source_key=f"album:{key}"[:512], category="library",
                            payload={"album": album_name.get(key), "album_ids": albums, "candidates": choices,
                                     "entity_type": "album"},
                            actions=["confirm", "choose", "keep_separate", "skip", "defer"],
                            mapping_id=ids.get(("", "album", key)))  # fmt: skip
                counts["review"] += 1
            artist_views = artist_choices(db, {uuid.UUID(a) for _, _, ids_ in artist_reviews for a in ids_})
            for key, name, candidates in artist_reviews:
                if mappings.settled(existing_artists.get(key)):
                    continue
                choices = [artist_views[uuid.UUID(a)] for a in candidates if uuid.UUID(a) in artist_views]
                reviews.add(db, job=job, source_id=source.id, owner_id=_owner(source, job), kind="ambiguous_artist",
                            source_key=f"artist:{key}"[:512], category="library",
                            payload={"name": name, "artist_ids": candidates, "candidates": choices,
                                     "entity_type": "artist"},
                            actions=["choose", "keep_separate", "skip", "defer"],
                            mapping_id=ids.get(("", "artist", key)))  # fmt: skip
                counts["review"] += 1
    return counts


def _album_choices(db: Session, album_ids: set[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    """Albums as review candidates (what a person needs to tell editions apart)."""
    if not album_ids:
        return {}
    rows = db.scalars(select(Album).where(in_values(Album.id, list(album_ids)))).unique()
    return {a.id: {"dest_type": "album", "dest_id": str(a.id), "title": a.title,
                   "artists": [a.album_artist.name] if a.album_artist is not None else [], "album": None,
                   "duration_ms": None, "detail": str(a.release_year) if a.release_year else None}
            for a in rows}  # fmt: skip


def artist_choices(db: Session, artist_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    """Library artists as review candidates, with what tells same-named artists apart (how many recordings credit
    them, their MusicBrainz id)."""
    wanted = list(dict.fromkeys(artist_ids))
    if not wanted:
        return {}
    credited: dict[uuid.UUID, int] = {
        row[0]: int(row[1])
        for row in db.execute(select(TrackArtist.artist_id, func.count(func.distinct(TrackArtist.track_id)))
                              .where(in_values(TrackArtist.artist_id, wanted)).group_by(TrackArtist.artist_id))
    }  # fmt: skip
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for a in db.scalars(select(Artist).where(in_values(Artist.id, wanted))):
        count = int(credited.get(a.id, 0))
        detail = f"{count} recording{'' if count == 1 else 's'} in the library"
        if a.musicbrainz_id:
            detail += f" · MusicBrainz {str(a.musicbrainz_id)[:8]}"
        out[a.id] = {"dest_type": "artist", "dest_id": str(a.id), "title": a.name, "artists": [], "album": None,
                     "duration_ms": None, "detail": detail}  # fmt: skip
    return out


def track_choices(db: Session, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The matcher's candidates (track ids) as review candidates a person can recognize: title, artists, album and
    length, best first (a recording that left the library is left out)."""
    wanted: list[uuid.UUID] = []
    for c in candidates:
        try:
            wanted.append(uuid.UUID(str(c.get("track_id") or c.get("dest_id"))))
        except (TypeError, ValueError):
            continue
    tracks = _tracks_exist(db, wanted)
    out = []
    for c, track_id in zip(candidates, wanted, strict=False):
        t = tracks.get(track_id)
        if t is None:
            continue
        out.append({"dest_type": "track", "dest_id": str(t.id), "track_id": str(t.id), "title": t.title,
                    "artists": [a.name for a in t.display_artists][:5],
                    "album": t.album.title if t.album is not None else None, "duration_ms": t.duration_ms,
                    "confidence": c.get("confidence"), "state": c.get("state")})  # fmt: skip
    return out


def _owner(source: MigrationSource, job: MigrationJob | None) -> uuid.UUID:
    return job.owner_id if job is not None and job.owner_id else source.owner_id


# --- review items for recordings ------------------------------------------------------------------------------------


def review_recordings(db: Session, source: MigrationSource, pairs: list[tuple[TrackRecord, Resolution]], *,
                      job: MigrationJob | None, opts: MatchOptions, category: str, owner_id: uuid.UUID | None = None
                      ) -> int:  # fmt: skip
    """Review items for what a person has to decide: conflicts (``incorrect_version``), candidates
    (``unmatched_recording`` with the candidates) and, when the plan asks, recordings with no candidate."""
    added = 0
    owner = owner_id or _owner(source, job)
    for record, r in pairs:
        if not r.source_key or r.state in USABLE or r.state in ("skipped", "rejected"):
            continue
        choices = track_choices(db, r.candidates) if r.candidates else []
        if r.state == "conflicting":
            if not opts.review_candidates:
                continue
            kind, actions = "incorrect_version", ["choose", "search", "keep_separate", "skip", "defer"]
        elif r.state in ("possible", "review"):
            if not opts.review_candidates:
                continue
            # confirm only when there is one suggestion to confirm; with several a person chooses among them
            kind = "unmatched_recording"
            actions = [
                *(["confirm"] if len(choices) == 1 else []),
                "choose",
                "search",
                "keep_separate",
                "skip",
                "defer",
            ]
        elif r.state == "unmatched" and opts.review_unmatched and r.reason != "Kept separate by a person.":
            kind, actions = "unmatched_recording", ["search", "choose", "create_wishlist", "skip", "defer"]
        else:
            continue
        payload = {"title": (record.title or "")[:300], "artists": [a[:200] for a in record.artists[:5]],
                   "album": (record.album or "")[:300] or None, "duration_ms": record.duration_ms,
                   "isrc": record.isrc, "state": r.state, "reason": r.reason, "candidates": choices,
                   "entity_type": "track",
                   "external_recording_id": str(r.external_recording_id) if r.external_recording_id else None}  # fmt: skip
        made = reviews.add(db, job=job, source_id=source.id, owner_id=owner, kind=kind,
                           source_key=f"track:{r.source_key}"[:512], category=category, payload=payload,
                           actions=actions, mapping_id=r.mapping_id)  # fmt: skip
        added += int(made is not None)
    return added


# --- the library category -----------------------------------------------------------------------------------------


def _sample(
    ctx: Any, category: str, *, budget_s: float, limit: int
) -> tuple[list[TrackRecord], bool, int | None]:
    """Records of a category for a preview: as many as fit the time and count budget; ``(records, complete,
    total)``."""
    started = time.monotonic()
    out: list[TrackRecord] = []
    total: int | None = None
    complete = False
    pages = ctx.adapter.iter_records(ctx.adapter_ctx, category, None)
    for page in pages:
        if total is None and getattr(page, "total", None) is not None:
            total = int(page.total)
        out.extend(r for r in page.records if isinstance(r, TrackRecord))
        if page.cursor is None:
            complete = True
            break
        if len(out) >= limit or time.monotonic() - started > budget_s:
            break
    return out, complete, total


def _estimate_library(pctx: Any) -> Any:
    from sonara.services.migrate.adapters.base import CategoryEstimate

    opts = match_options(pctx.db, pctx.plan)
    records, complete, total = _sample(pctx, pctx.category, budget_s=5.0, limit=20000)
    counts = estimate(pctx.db, pctx.source, records, budget_s=10.0, options=opts)
    full = complete and counts["sampled"] == len(records)
    est = CategoryEstimate(category=pctx.category, records=len(records) if complete else total,
                           details={"sample": counts, "complete": full})  # fmt: skip
    if full:
        est.matched = counts["exact"] + counts["verified"]
        est.unmatched = counts["unmatched"]
        est.conflicts = counts["conflicting"]
        est.review = (counts["candidate"] + counts["conflicting"]) if opts.review_candidates else 0
        if opts.review_unmatched:
            est.review += counts["unmatched"]
    else:
        est.warnings.append(f"Estimated on {counts['sampled']} of "
                            f"{total if total is not None else 'an unknown number of'} recordings.")  # fmt: skip
    return est


def _match_library(ctx: Any, records: list[Any]) -> list[Any]:
    opts = match_options(ctx.db, ctx.plan)
    tracks = [r for r in records if isinstance(r, TrackRecord)]
    found = resolve(ctx.db, ctx.source, tracks, source_user_id=ctx.scope.source_user_id, job=ctx.job,
                    references=opts.reference_unmatched, options=opts)  # fmt: skip
    return list(zip(tracks, found, strict=True))


def _apply_library(ctx: Any, pairs: list[Any]) -> Any:
    from sonara.services.migrate.engine import BatchResult

    result = BatchResult()
    opts = match_options(ctx.db, ctx.plan)
    for _record, r in pairs:
        if not r.source_key:
            result.fail("#", "The source gave this recording no id.", "TrackRecord")
        elif r.usable():
            result.matched += 1
        elif r.state in ("conflicting", "rejected"):
            result.rejected += 1
        elif r.state in ("skipped", "unmatched"):
            result.skipped += 1
    result.review += review_recordings(
        ctx.db, ctx.source, pairs, job=ctx.job, opts=opts, category=ctx.category
    )
    counts = map_albums_and_artists(
        ctx.db, ctx.source, [p for p in pairs if p[1].source_key], job=ctx.job, opts=opts
    )
    result.review += counts["review"]
    return result


def _rollback_library(
    db: Session, job: MigrationJob, entries: list[MigrationJournalEntry], dry_run: bool
) -> Any:
    """Undo what the library category wrote: the service ids it linked to recordings, and a Sonara bundle's
    recording relationships (the generic rules: removed unless changed or used since; compositions made for them stay,
    like recordings, listed for review). Mappings are the source's record; reference recordings are shared and
    inert."""
    from sonara.services.migrate import rollback
    from sonara.services.migrate.engine import RollbackOutcome

    outcome = RollbackOutcome()
    tally = rollback.Tally()
    for entry in entries:
        if entry.target_table in ("recording_relationships", "compositions"):
            savepoint = db.begin_nested() if dry_run else None
            state = rollback.generic_entry(db, job, entry, tally)
            if savepoint is not None:
                savepoint.rollback()
            {"reverted": outcome.reverted, "kept_modified": outcome.kept_modified,
             "kept_referenced": outcome.kept_referenced, "review": outcome.review}[state].append(entry.id)  # fmt: skip
            continue
        if entry.target_table != "track_external_ids" or entry.op != "created":
            outcome.notes.append(f"Nothing to undo for {entry.target_table}.")
            outcome.kept_referenced.append(entry.id)
            continue
        provider, _, external_id = entry.target_id.partition(":")
        row = db.get(TrackExternalId, (provider, external_id))
        if row is None:
            outcome.reverted.append(entry.id)
        elif row.source != EXTERNAL_ID_SOURCE:
            outcome.kept_modified.append(entry.id)
        else:
            if not dry_run:
                db.execute(delete(TrackExternalId).where(TrackExternalId.provider == provider,
                                                         TrackExternalId.external_id == external_id))  # fmt: skip
            outcome.reverted.append(entry.id)
    outcome.notes.extend(tally.notes)
    return outcome


def _finish_library(sctx: Any) -> None:
    """After the recordings: a Sonara bundle's recording relationships (``bundles.import_relationships``)."""
    from sonara.services.migrate import bundles

    bundles.import_relationships(sctx)


def _register() -> None:
    from sonara.services.migrate.engine import IDENTITY_BATCH_MAX, register_category

    register_category("library", estimate=_estimate_library, match=_match_library, apply=_apply_library,
                      finish=_finish_library, rollback=_rollback_library, batch_size=IDENTITY_BATCH_MAX)  # fmt: skip


_register()

__all__ = [
    "MatchOptions",
    "Resolution",
    "correct",
    "estimate",
    "match_options",
    "resolve",
    "validate_matching",
]
