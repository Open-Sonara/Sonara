"""Original-recording discovery (§48.9, §48.10).

For a cover, remix, nightcore edit or other alternative version whose original (or the recording it was made
from) isn't in the library, Sonara works out who and what the original is, searches the library and the enabled
providers, validates what they return, and keeps the result in a **missing-original record** (see
:mod:`missing`), library-wide. The original's identity comes from, best first:

1. MusicBrainz: the recording this one is a remix or edit of (its title, artist, ISRCs, first release);
2. the recording an edit was made from when credits say so: a nightcore of a cover is made from the cover;
3. the composition's original artist or the recording's ``original_artist`` credit;
4. the recording's own artist, for versions an artist usually makes of their own songs (not covers);
5. the title alone: then the original isn't established, candidates get at most 0.5, and nothing automatic happens.

A candidate must be the same song (base title), by that artist, without version markers of its own (a cover is
accepted when it is the direct source), and its length must fit the kind of version: a nightcore at 1.25x runs
about 0.8 times the original's length. An ISRC from MusicBrainz confirms it; the version's own ISRC rules it out
(it is the same recording); a release after the version counts against it. Every check is kept as evidence.

What happens next follows each person's mode, globally or per version type (:mod:`policy`):

* ``disabled`` — nothing; ``suggest`` — shown on the track page; ``ask`` — a notification asks;
* ``wishlist`` — added to the wishlist; ``auto`` — acquired from an authorized source when the match is
  confident enough, within the daily and weekly limits (and only with permission to request downloads).

When the original arrives (or turns out to be in the library), the version is linked to it (``method``
``acquired_original`` / ``library_original``, origin ``discovery``): confirmed from the versions settings'
``auto_confirm`` or when a person confirmed the candidate, otherwise waiting for review. Originals never replace
versions in playlists. Recordings Sonara acquired by itself never start another search (no chains).
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.errors import IntegrationError, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    DiscoveryCandidate,
    ExternalRecording,
    ExternalRecordingIdentifier,
    MissingOriginalRecord,
    Notification,
    Playlist,
    PlaylistEntry,
    RecordingRelationship,
    Track,
    User,
    UserTrackStatistics,
    WishlistItem,
)
from sonara.providers.catalog.base import ExternalTrack
from sonara.services.external_discovery import engine, sources, wishlist
from sonara.services.external_discovery.policy import MODES, Policy, automatic_tracks, policy, room
from sonara.services.library.text import fold
from sonara.services.versions import detect

logger = logging.getLogger(__name__)
__all__ = ["MODES", "Policy", "policy"]
_PLAIN = {"original", "remastered", "explicit", "clean", "radio_edit"}
TITLE_ONLY_CAP = 0.5
BASE_CONFIDENCE = {"musicbrainz": 0.9, "credit": 0.85, "cover_artist": 0.85, "performer": 0.75, "none": 0.45}
METHOD_ARRIVED, METHOD_IN_LIBRARY, METHOD_VERSION = (
    "acquired_original",
    "library_original",
    "acquired_version",
)
ORIGIN = "discovery"
# Types never made by the original artist themselves (their own artist doesn't hint at the original's).
_OTHER_PERFORMERS = {"cover", "translation"}


def effective_mode(prefs: Any, slugs: list[str] | set[str]) -> str:
    """The mode a preferences row asks for (kept for callers with a row; :func:`policy` knows the defaults)."""
    return Policy(mode=prefs.original_mode, overrides=dict(prefs.original_overrides or {})).mode_for(slugs)


def _sources(db: Session) -> list[sources.Source]:
    return [s for s in sources.available(db) if s.provider is not None]


def original_info(db: Session, track: Track) -> dict[str, Any]:
    """Is this recording a version, and is its original (or the recording it was made from) in the library?"""
    from sonara.services.versions import views

    v = views.track_versions(db, track)
    slugs = {a.version_slug for a in v.types if a.status != "rejected"}
    is_version = bool(slugs - _PLAIN)
    parent = v.derived_from[0][1] if v.derived_from else None
    original = v.original or parent
    return {"is_version": is_version, "missing": is_version and original is None, "original": original,
            "slugs": slugs, "title": v.original_title or detect.parse(track.title).base_title,
            "artist": v.original_artist, "v": v}  # fmt: skip


# --- who and what the original is ------------------------------------------------------------------------------


@dataclass(slots=True)
class Identity:
    title: str
    artist: str | None
    source: str  # musicbrainz | cover_artist | credit | performer | none
    accepts: frozenset[str] = (
        frozenset()
    )  # version types a candidate may carry (the cover, for a direct source)
    musicbrainz_recording_id: str | None = None
    isrcs: frozenset[str] = frozenset()
    release_year: int | None = None
    length_ms: int | None = None
    composition_id: uuid.UUID | None = None
    work_id: uuid.UUID | None = None

    @property
    def established(self) -> bool:
        return self.source != "none"

    def describe(self) -> str:
        return {"musicbrainz": "MusicBrainz names the recording this one was made from",
                "cover_artist": "the credits name the cover this edit was made from",
                "credit": "the original artist is credited", "performer": "by the same artist",
                "none": "only the title is known"}[self.source]  # fmt: skip


def parent_recording_id(data: dict[str, Any] | None) -> str | None:
    """The recording a MusicBrainz recording is a remix, edit or mashup of (forward recording links)."""
    for rel in (data or {}).get("relations") or []:
        if (isinstance(rel, dict) and rel.get("target-type") == "recording" and rel.get("direction") == "forward"
                and rel.get("type") in detect.MB_RECORDING_LINKS and isinstance(rel.get("recording"), dict)):  # fmt: skip
            target = rel["recording"].get("id")
            if target:
                return str(target)
    return None


def parse_mb_recording(data: dict[str, Any] | None) -> dict[str, Any] | None:
    """Title, artist, ISRCs, length and first release year of a MusicBrainz recording."""
    if not isinstance(data, dict) or not data.get("title"):
        return None
    credits = [c for c in data.get("artist-credit") or [] if isinstance(c, dict)]
    artist = (
        next((str(c.get("name") or (c.get("artist") or {}).get("name") or "") for c in credits), "") or None
    )
    date = str(data.get("first-release-date") or "")
    return {"id": str(data.get("id") or ""), "title": str(data["title"]), "artist": artist,
            "isrcs": sorted({str(i).upper() for i in data.get("isrcs") or [] if i}),
            "length_ms": data.get("length") if isinstance(data.get("length"), int) else None,
            "year": int(date[:4]) if date[:4].isdigit() else None}  # fmt: skip


def _musicbrainz_parent(
    db: Session, track: Track, record: MissingOriginalRecord | None
) -> dict[str, Any] | None:
    """The MusicBrainz recording this one was made from (looked up once, then kept in the record's evidence)."""
    cached = (record.evidence or {}).get("parent") if record is not None else None
    if isinstance(cached, dict):
        return cached if cached.get("title") else None
    if not track.musicbrainz_recording_id:
        return None
    from sonara.services import providers
    from sonara.services.versions.service import musicbrainz_enabled

    if not musicbrainz_enabled(db) or "musicbrainz" in providers.disabled(db):
        return None
    from sonara.providers.metadata import musicbrainz as mb

    try:
        parent_id = parent_recording_id(mb.get_json(f"recording/{track.musicbrainz_recording_id}",
                                                    {"inc": "recording-rels"}))  # fmt: skip
        parsed = parse_mb_recording(mb.get_json(f"recording/{parent_id}", {"inc": "artist-credits+isrcs"})) \
            if parent_id else None  # fmt: skip
    except Exception:
        logger.info("MusicBrainz parent recording unavailable", extra={"track_id": str(track.id)})
        return None
    if record is not None:
        record.evidence = {**(record.evidence or {}), "parent": parsed or {"none": True}}
    return parsed


def identity(
    db: Session, track: Track, info: dict[str, Any], record: MissingOriginalRecord | None = None
) -> Identity:
    from sonara.services.versions.service import types_map

    v, slugs, title = info["v"], set(info["slugs"]), info["title"]
    lead = v.compositions[0][0] if v.compositions else None
    common: dict[str, Any] = {"composition_id": lead.id if lead else None,
                              "work_id": lead.musicbrainz_work_id if lead else None}  # fmt: skip
    parent = _musicbrainz_parent(db, track, record)
    if parent is not None:
        return Identity(title=detect.parse(parent["title"]).base_title or parent["title"], artist=parent.get("artist"),
                        source="musicbrainz", accepts=frozenset(detect.parse(parent["title"]).slugs),
                        musicbrainz_recording_id=parent.get("id") or None, isrcs=frozenset(parent.get("isrcs") or []),
                        release_year=parent.get("year"), length_ms=parent.get("length_ms"), **common)  # fmt: skip
    types = types_map(db)
    edits = {s for s in slugs if s in types and types[s].category == "edit"}
    cover_artist = next((c.name for c in v.credits if c.role == "cover_artist"), None)
    if edits and cover_artist:
        independent = frozenset(s for s, t in types.items() if t.category in ("performance", "arrangement"))
        return Identity(
            title=title, artist=cover_artist, source="cover_artist", accepts=independent, **common
        )
    if info["artist"]:
        return Identity(title=title, artist=info["artist"], source="credit", **common)
    performer = track.primary_artists[0].name if track.primary_artists else None
    if performer and not slugs & _OTHER_PERFORMERS:
        return Identity(title=title, artist=performer, source="performer", **common)
    return Identity(title=title, artist=None, source="none", **common)


# --- validating candidates -------------------------------------------------------------------------------------


@dataclass(slots=True)
class Assessment:
    confidence: float
    reasons: list[dict[str, str]] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    slugs: set[str] = field(default_factory=set)


def length_fits(
    slugs: set[str], version_ms: int | None, candidate_ms: int | None
) -> tuple[bool | None, float | None]:
    """Does the candidate's length fit this kind of version? (fits or None when unknown, original/version ratio)

    Speed edits change the length by the tempo: nightcore and sped up 1.05-1.6 times shorter, slowed and daycore
    0.6-0.95; 8D audio keeps it. An extended mix is longer than its original. Other versions only need a sane
    ratio (0.4-2.5)."""
    if not version_ms or not candidate_ms:
        return None, None
    ratio = candidate_ms / version_ms
    if slugs & detect.FASTER_EDITS:
        return 1.05 <= ratio <= 1.6, ratio
    if slugs & detect.SLOWER_EDITS:
        return 0.6 <= ratio <= 0.95, ratio
    if "8d_audio" in slugs:
        return 0.95 <= ratio <= 1.05, ratio
    if "extended_mix" in slugs:
        return 0.3 <= ratio <= 1.0, ratio
    return 0.4 <= ratio <= 2.5, ratio


def _same_artist(names: list[str], artist: str) -> bool:
    wanted = fold(artist)
    return any(fold(n) == wanted for n in names)


_DASH = "[-:|–—]"  # noqa: RUF001 - dashes are intentional


def same_song(title: str, key: str, artist: str | None) -> bool:
    """Is ``title`` the song with base-title ``key``, also when it names the artist ("Artist - Song",
    "Song (Nightcore) - Artist")?"""
    if detect.title_key(title) == key:
        return True
    if not artist or not artist.strip():
        return False
    name = re.escape(artist.strip())
    rest = re.sub(rf"^\s*{name}\s*{_DASH}\s*", "", title, flags=re.IGNORECASE)
    rest = re.sub(rf"\s*{_DASH}\s*{name}\s*(?=$|[\(\[])", " ", rest, flags=re.IGNORECASE)
    return rest != title and detect.title_key(rest) == key


def _version_year(track: Track) -> int | None:
    year = track.release_year
    if not year and track.album is not None:
        year = track.album.original_year or track.album.release_year
    return int(year) if year else None


def assess(ext: ExternalTrack, ident: Identity, track: Track, slugs: set[str]) -> Assessment | None:
    """Is ``ext`` the original (or the recording this version was made from)? None when it can't be."""
    if not ext.artists or not same_song(
        ext.title, detect.title_key(ident.title), ident.artist or ext.artists[0]
    ):
        return None
    theirs = detect.parse(ext.title).slugs - _PLAIN
    if theirs - ident.accepts:
        return None  # a version itself
    if ident.artist is not None and not _same_artist(ext.artists, ident.artist):
        return None
    if track.isrc and ext.isrc and ext.isrc.upper() == track.isrc.upper():
        return None  # the version itself, listed again
    out = Assessment(BASE_CONFIDENCE[ident.source], slugs=theirs)
    out.evidence["identity"] = ident.source
    if ident.artist:
        out.reasons.append({"code": "artist", "text": f"By {ident.artist}: {ident.describe()}."})
    else:
        out.reasons.append(
            {"code": "title_only", "text": "Only the title matches; the original artist isn't known."}
        )
    if ident.isrcs and ext.isrc and ext.isrc.upper() in ident.isrcs:
        out.confidence = max(out.confidence, 0.97)
        out.evidence["isrc"] = ext.isrc.upper()
        out.reasons.append(
            {"code": "isrc", "text": "MusicBrainz lists its ISRC for the recording this was made from."}
        )
    fits, ratio = length_fits(slugs, track.duration_ms, ext.duration_ms)
    if ratio is not None:
        out.evidence["length_ratio"] = round(ratio, 3)
    if fits is False:
        return None
    if fits and slugs & (detect.FASTER_EDITS | detect.SLOWER_EDITS):
        out.confidence += 0.05
        kind = detect.NAMES.get(detect.main_type(slugs) or "", "speed").lower()
        out.reasons.append(
            {"code": "length", "text": f"Its length fits a {kind} edit ({ratio:.2f}x this version's)."}
        )
    year = _version_year(track)
    if ext.release_year and year:
        out.evidence["release_year"] = ext.release_year
        if ext.release_year > year:
            out.confidence -= 0.1
            out.reasons.append(
                {"code": "year", "text": f"Released in {ext.release_year}, after this version ({year})."}
            )
        else:
            out.confidence += 0.02
    if ident.release_year and ext.release_year == ident.release_year:
        out.confidence += 0.02
    out.confidence = min(out.confidence, 0.98 if ident.established else TITLE_ONLY_CAP)
    return out


# --- searching -------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Found:
    row: DiscoveryCandidate
    recording: ExternalRecording
    assessment: Assessment
    provider: str
    external_id: str


def _collect(db: Session, track: Track, ident: Identity, slugs: set[str],
             rejected: set[uuid.UUID]) -> tuple[dict[uuid.UUID, _Found], tuple[uuid.UUID, Assessment] | None]:  # fmt: skip
    """Candidates by recording, or a library track that is the original after all."""
    found: dict[uuid.UUID, _Found] = {}
    query = f"{ident.artist or ''} {ident.title}".strip()
    for source in _sources(db):
        for ext in source.search(query, limit=10):
            assessment = assess(ext, ident, track, slugs)
            if assessment is None:
                continue
            rec = engine.upsert_recording(db, ext)
            if rec.id in rejected:
                continue
            local = engine.match_local(db, rec)
            if local is not None and local != track.id:
                return {}, (local, assessment)
            current = found.get(rec.id)
            if current is None:
                row = DiscoveryCandidate(user_id=None, recording_id=rec.id, section="original_recordings",
                                         related_track_id=track.id, score=assessment.confidence,
                                         confidence=round(assessment.confidence, 3), providers=[ext.provider],
                                         reasons=[{"code": "original", "text": f"The original of “{track.title}”."},
                                                  *assessment.reasons])  # fmt: skip
                found[rec.id] = _Found(row, rec, assessment, ext.provider, ext.id[:200])
            elif ext.provider not in current.row.providers:
                current.row.providers = [*current.row.providers, ext.provider]
                current.row.confidence = round(min(0.98 if ident.established else TITLE_ONLY_CAP,
                                                   (current.row.confidence or 0) + 0.04), 3)  # fmt: skip
                current.row.score = current.row.confidence
    return found, None


def _ref(f: _Found, why: str) -> dict[str, Any]:
    return {"recording_id": str(f.recording.id), "title": f.recording.title, "artists": list(f.recording.artists),
            "release_year": f.recording.release_year, "provider": f.provider, "external_id": f.external_id,
            "why": why}  # fmt: skip


def _historical(ident: Identity, found: list[_Found], slugs: set[str]) -> dict[str, dict[str, Any] | None]:
    """The earliest known, best-known and direct-source recordings, each only when it is established."""
    out: dict[str, dict[str, Any] | None] = {"earliest": None, "best_known": None, "direct_source": None}
    if not ident.established or not found:
        return out
    dated = [f for f in found if f.recording.release_year]
    if dated:
        first = min(dated, key=lambda f: f.recording.release_year or 9999)
        out["earliest"] = _ref(first, f"The earliest release found ({first.recording.release_year}).")
    by_providers = sorted(found, key=lambda f: -len(f.row.providers))
    if len(by_providers[0].row.providers) >= 2 and (
        len(by_providers) == 1 or len(by_providers[0].row.providers) > len(by_providers[1].row.providers)
    ):
        out["best_known"] = _ref(
            by_providers[0], f"Found on the most services ({len(by_providers[0].row.providers)})."
        )
    best = max(found, key=lambda f: f.row.confidence or 0)
    if ident.source in ("musicbrainz", "cover_artist"):
        out["direct_source"] = _ref(best, ident.describe()[:1].upper() + ident.describe()[1:] + ".")
    elif slugs & (detect.FASTER_EDITS | detect.SLOWER_EDITS) and "length_ratio" in best.assessment.evidence:
        out["direct_source"] = _ref(best, "Its length fits the speed change.")
    return out


def search(db: Session, track: Track) -> list[DiscoveryCandidate]:
    """Find candidates for the original of an alternative version (library-wide, kept for everyone)."""
    from sonara.services.external_discovery import missing

    info = original_info(db, track)
    record = missing.sync_record(db, track, info)
    if record is None or record.status == "resolved":
        return []
    if record.confirmed_by_id is not None and record.candidate_recording_id is not None:
        return _check_confirmed(db, track, record)
    ident = identity(db, track, info, record)
    record.original_title, record.original_artist = (
        ident.title[:500],
        (ident.artist or None) and ident.artist[:500],
    )
    record.identity_source, record.composition_id, record.musicbrainz_work_id = (
        ident.source,
        ident.composition_id,
        ident.work_id,
    )
    record.musicbrainz_recording_id = (
        uuid.UUID(ident.musicbrainz_recording_id) if _is_uuid(ident.musicbrainz_recording_id) else None
    )
    rejected = missing.rejected_recordings(db, track.id)
    slugs = set(info["slugs"])
    found, local = _collect(db, track, ident, slugs, rejected)
    if not found and local is None and ident.source == "performer":
        ident = Identity(title=ident.title, artist=None, source="none", composition_id=ident.composition_id,
                         work_id=ident.work_id)  # fmt: skip
        record.identity_source, record.original_artist = "none", None
        found, local = _collect(db, track, ident, slugs, rejected)
    record.last_searched_at = utcnow()
    if local is not None:
        original = db.get(Track, local[0])
        if original is not None and ident.established:
            link(db, track, original, confidence=local[1].confidence, method=METHOD_IN_LIBRARY,
                 evidence={**local[1].evidence, "found_in_library": True})  # fmt: skip
        else:
            from sonara.services.versions.service import request_detection

            request_detection(db, [track.id])
        missing.sync_record(db, track)
        db.flush()
        return []
    db.execute(delete(DiscoveryCandidate).where(DiscoveryCandidate.user_id.is_(None), DiscoveryCandidate.related_track_id == track.id,
                                                DiscoveryCandidate.section == "original_recordings"))  # fmt: skip
    for f in found.values():
        db.add(f.row)
    db.flush()
    ordered = sorted(found.values(), key=lambda f: -(f.row.confidence or 0))
    before = record.candidate_recording_id
    best = ordered[0] if ordered else None
    record.candidate_recording_id = best.recording.id if best else None
    record.candidate_provider, record.candidate_external_id = (
        (best.provider, best.external_id) if best else (None, None)
    )
    record.confidence = best.row.confidence if best else None
    record.evidence = {**{k: v for k, v in (record.evidence or {}).items() if k in ("parent",)},
                       **(best.assessment.evidence if best else {}), "candidates": len(ordered),
                       "providers": list(best.row.providers) if best else []}  # fmt: skip
    if best is None or best.recording.id != before:
        record.confirmed_by_id, record.confirmed_at = None, None
    history = _historical(ident, ordered, slugs)
    record.earliest, record.best_known, record.direct_source = (
        history["earliest"],
        history["best_known"],
        history["direct_source"],
    )
    missing.refresh(db, record)
    if best is not None and best.recording.id != before:
        announce(
            db, track.id, best.recording, best.provider, best.external_id, best.row.confidence, resolved=False
        )
    db.flush()
    return [f.row for f in ordered]


def _check_confirmed(db: Session, track: Track, record: MissingOriginalRecord) -> list[DiscoveryCandidate]:
    """A person confirmed (or chose) the original: Sonara stops guessing and only looks for it in the library, where
    the version is linked to it in their name."""
    from sonara.services.external_discovery import missing

    record.last_searched_at = utcnow()
    rec = db.get(ExternalRecording, record.candidate_recording_id)
    local = (rec.local_track_id or engine.match_local(db, rec)) if rec is not None else None
    original = db.get(Track, local) if local is not None and local != track.id else None
    if original is not None:
        link(db, track, original, confidence=1.0, method=METHOD_IN_LIBRARY,
             evidence={"confirmed": True, "found_in_library": True}, reviewer=record.confirmed_by_id)  # fmt: skip
        missing.sync_record(db, track)
        db.flush()
        return []
    db.flush()
    return candidates(db, track)


def _is_uuid(value: str | None) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return bool(value)


def announce(db: Session, track_id: uuid.UUID, rec: ExternalRecording, provider: str | None, external_id: str | None,
             confidence: float | None, *, resolved: bool, original_track_id: uuid.UUID | None = None) -> None:  # fmt: skip
    """``track.original_discovered``: a candidate for a version's original was found, or the original arrived."""
    from sonara.services import hooks

    payload: dict[str, Any] = {"track_id": str(track_id), "confidence": confidence, "resolved": resolved,
                               "candidate": {"title": rec.title, "artist": rec.artists[0] if rec.artists else None,
                                             "provider": provider, "external_id": external_id,
                                             "recording_id": str(rec.id)}}  # fmt: skip
    if original_track_id is not None:
        payload["original_track_id"] = str(original_track_id)
    hooks.emit(db, "track.original_discovered", payload)


def candidates(db: Session, track: Track, *, user: User | None = None) -> list[DiscoveryCandidate]:
    """The candidates for a version's original, best first (the one a person confirmed before the rest), without the
    ones rejected for everyone or by ``user``."""
    from sonara.services.external_discovery import missing

    rejected = missing.rejected_recordings(db, track.id, user=user)
    record = db.get(MissingOriginalRecord, track.id)
    confirmed = record.candidate_recording_id if record is not None and record.confirmed_by_id else None
    rows = db.scalars(select(DiscoveryCandidate).where(DiscoveryCandidate.user_id.is_(None),
                                                       DiscoveryCandidate.related_track_id == track.id,
                                                       DiscoveryCandidate.section == "original_recordings")
                      .order_by(DiscoveryCandidate.confidence.desc()))  # fmt: skip
    return sorted(
        (r for r in rows if r.recording_id not in rejected), key=lambda r: r.recording_id != confirmed
    )


# --- linking -------------------------------------------------------------------------------------------------


def link(db: Session, version: Track, original: Track, *, confidence: float, method: str, evidence: dict[str, Any],
         reviewer: uuid.UUID | None = None) -> RecordingRelationship | None:  # fmt: skip
    """Link a version to its original (or the recording it was made from): ``recording_of`` the original's
    composition and, for edits and derivatives, ``derived_from`` the original. Origin ``discovery``: detection
    keeps them (it neither rewrites nor drops them). Confirmed when a person confirmed the candidate
    (``reviewer``) or from ``auto_confirm``; otherwise they wait in the review queue."""
    from sonara.services.versions import service as versions

    if version.id == original.id:
        return None
    types = versions.types_map(db)
    mine = set(versions.known_types(db, [version]).get(version.id, []))
    status = (
        "confirmed" if reviewer is not None or confidence >= versions.config(db).auto_confirm else "suggested"
    )
    evidence = {**evidence, "discovery": method}
    theirs = set(versions.known_types(db, [original]).get(original.id, []))
    made: RecordingRelationship | None = None
    composition_id = versions.primary_compositions(db, [original.id]).get(original.id)
    if composition_id is None and versions._looks_original(theirs, types):
        composition_id = versions._composition_of(db, original, types).id
    if composition_id is not None:
        made = versions._link(db, version.id, composition_id=composition_id, confidence=confidence, method=method,
                              evidence=evidence, status=status, origin=ORIGIN)  # fmt: skip
    derived = any(s in types and types[s].category in versions.DERIVED_CATEGORIES and types[s].category != "release"
                  for s in mine) and "medley" not in mine  # fmt: skip
    if derived:
        made = versions._link(db, version.id, related_track_id=original.id, confidence=confidence, method=method,
                              evidence=evidence, status=status, origin=ORIGIN) or made  # fmt: skip
    if reviewer is not None:
        for row in db.scalars(select(RecordingRelationship).where(RecordingRelationship.track_id == version.id,
                                                                  RecordingRelationship.origin == ORIGIN,
                                                                  RecordingRelationship.method == method)):  # fmt: skip
            row.status, row.reviewed_by_id, row.reviewed_at = "confirmed", reviewer, utcnow()
    db.flush()
    if derived and made is not None and made.status == "confirmed":
        versions._performance_credits(db, version, original, types, mine)
    versions._touch(db, version.id, original.id)
    return made


# --- chosen by a person ----------------------------------------------------------------------------------------


def choose_track(db: Session, user: User, version: Track, original: Track) -> None:
    """A person names the library track that is this version's original (or, for edits and derivatives, the
    recording it was made from). Confirmed, hand-made links (origin ``user``): ``recording_of`` the song the original
    performs, which gets it as its original recording when it has none (a placeholder song made for the version
    is merged into it), and ``derived_from`` the original for edits and derivatives."""
    from sonara.models import Composition
    from sonara.services.versions import service as versions

    if version.id == original.id:
        raise ValidationFailed({"track_id": ["choose another recording than this one"]})
    types = versions.types_map(db)
    mine = set(versions.known_types(db, [version]).get(version.id, []))
    theirs = set(versions.known_types(db, [original]).get(original.id, []))
    derived = any(s in types and types[s].category in versions.DERIVED_CATEGORIES and types[s].category != "release"
                  for s in mine) and "medley" not in mine  # fmt: skip
    looks_original = versions._looks_original(theirs, types)
    if derived and versions.creates_cycle(db, version.id, original.id):
        raise ValidationFailed({"track_id": ["that recording is made from this one"]})
    if not derived or looks_original:
        lead_id = versions.primary_compositions(db, [version.id]).get(version.id)
        lead = db.get(Composition, lead_id) if lead_id is not None else None
        theirs_id = versions.primary_compositions(db, [original.id]).get(original.id)
        song: Composition | None
        if theirs_id is None and lead is not None and lead.original_track_id is None:
            # The song this version performs is the one the original defines.
            versions._link(db, original.id, composition_id=lead.id, confidence=1.0, method="defines",
                           evidence={"defines": True}, status="confirmed")  # fmt: skip
            song = lead
        else:
            song = (
                db.get(Composition, theirs_id)
                if theirs_id is not None
                else versions._composition_of(db, original, types)
            )
            assert song is not None
            if (
                lead is not None
                and lead.id != song.id
                and lead.original_track_id is None
                and lead.origin == "auto"
            ):
                versions.merge_compositions(db, user, lead, song)
        if song.original_track_id is None:
            song.original_track_id = original.id
            if not song.original_artist_name and original.primary_artists:
                song.original_artist_name = original.primary_artists[0].name[:500]
        versions.add_relationship(db, user, version, kind="recording_of", composition_id=song.id)
    if derived:
        versions.add_relationship(db, user, version, kind="derived_from", related_track_id=original.id)
    db.flush()


MAX_LOOKUP = 30


def lookup(db: Session, track: Track, query: str, *, limit: int = 10) -> list[ExternalRecording]:
    """Recordings the enabled services find for a person's own words, to choose the original by hand. Nothing is
    left out by the automatic checks and nothing is kept as a candidate until it's chosen; only the version itself
    (its ISRC) is left out."""
    found: dict[uuid.UUID, ExternalRecording] = {}
    for source in _sources(db):
        for ext in source.search(query, limit=limit):
            if track.isrc and ext.isrc and ext.isrc.upper() == track.isrc.upper():
                continue
            rec = engine.upsert_recording(db, ext)
            if rec.local_track_id != track.id:
                found.setdefault(rec.id, rec)
            if len(found) >= MAX_LOOKUP:
                break
    db.flush()
    return list(found.values())


def resolve_link(db: Session, url: str) -> ExternalRecording:
    """The recording behind a pasted link to a track on one of the enabled services."""
    from sonara.providers.catalog import registry
    from sonara.providers.catalog.base import ProviderError

    ref = registry.detect(url.strip())
    if ref is None or ref.kind != "track":
        raise ValidationFailed({"url": ["paste a link to a track on one of your services"]})
    source = next((s for s in _sources(db) if s.provider is not None and s.provider.id == ref.provider), None)
    if source is None or source.provider is None:
        raise ValidationFailed({"url": ["that service isn't enabled on this server"]})
    try:
        ext = source.provider.get_track(ref.id)
    except ProviderError as exc:
        status = 404 if exc.code == "not_found" else 422 if exc.code == "unsupported" else 424
        raise IntegrationError(f"{source.name}: {exc}", code=f"integration_{exc.code}", status_code=status,
                               details={"provider": source.provider.id, "reason": exc.code}) from exc  # fmt: skip
    rec = engine.upsert_recording(db, ext)
    db.flush()
    return rec


def arrived(db: Session, item: WishlistItem) -> None:
    """A wishlist entry's recording reached the library: link it to the version it is the original of (or, for
    reverse discovery, to the original it is a version of). Never fails the caller."""
    if (
        item.related_track_id is None
        or item.track_id is None
        or item.origin not in ("original", "rule", "reverse")
    ):
        return
    try:
        with db.begin_nested():
            _arrived(db, item)
    except Exception:
        logger.warning("could not link an acquired recording", extra={"item": str(item.id)}, exc_info=True)


def _arrived(db: Session, item: WishlistItem) -> None:
    from sonara.services.external_discovery import missing

    assert item.related_track_id is not None
    assert item.track_id is not None
    if item.origin == "reverse":
        version, original = db.get(Track, item.track_id), db.get(Track, item.related_track_id)
        if version is None or original is None:
            return
        row = db.scalar(select(DiscoveryCandidate).where(DiscoveryCandidate.user_id == item.user_id,
                                                         DiscoveryCandidate.section == "alternative_versions",
                                                         DiscoveryCandidate.recording_id == item.recording_id))  # fmt: skip
        link(db, version, original, confidence=(row.confidence if row and row.confidence else 0.7),
             method=METHOD_VERSION, evidence={"wishlist_item_id": str(item.id)})  # fmt: skip
        return
    version, original = db.get(Track, item.related_track_id), db.get(Track, item.track_id)
    if version is None or original is None or version.id == original.id:
        return
    record = db.get(MissingOriginalRecord, version.id)
    if record is not None and record.status == "ignored":
        return
    confirmed = record is not None and record.confirmed_by_id is not None and \
        record.candidate_recording_id == item.recording_id  # fmt: skip
    if (
        record is not None
        and record.candidate_recording_id == item.recording_id
        and record.confidence is not None
    ):
        confidence = record.confidence
    else:
        row = db.scalar(select(DiscoveryCandidate).where(DiscoveryCandidate.user_id.is_(None),
                                                         DiscoveryCandidate.related_track_id == version.id,
                                                         DiscoveryCandidate.recording_id == item.recording_id))  # fmt: skip
        confidence = row.confidence if row is not None and row.confidence else 0.7
    if record is not None and record.identity_source == "none" and not confirmed:
        confidence = min(confidence, TITLE_ONLY_CAP)
    link(db, version, original, confidence=confidence, method=METHOD_ARRIVED,
         evidence={"wishlist_item_id": str(item.id), "recording_id": str(item.recording_id) if item.recording_id else None},
         reviewer=record.confirmed_by_id if confirmed and record is not None else None)  # fmt: skip
    rec = db.get(ExternalRecording, item.recording_id) if item.recording_id else None
    missing.sync_record(db, version)
    if rec is not None:
        ident = db.scalar(
            select(ExternalRecordingIdentifier)
            .where(ExternalRecordingIdentifier.recording_id == rec.id)
            .limit(1)
        )
        announce(db, version.id, rec, ident.provider if ident else None, ident.external_id if ident else None,
                 confidence, resolved=True, original_track_id=original.id)  # fmt: skip


# --- what each person wants ------------------------------------------------------------------------------------


def apply(db: Session, user: User, track: Track, found: list[DiscoveryCandidate] | None = None, *,
          p: Policy | None = None) -> str:  # fmt: skip
    """Do what this person wants with the best candidate for an original (skipping candidates rejected for
    everyone or dismissed by them, and anything they excluded)."""
    from sonara.services.external_discovery import missing
    from sonara.services.versions.service import active_types

    record = db.get(MissingOriginalRecord, track.id)
    if record is None or record.status in ("resolved", "ignored"):
        return "none"
    rejected = missing.rejected_recordings(db, track.id, user=user)
    rows = [
        c
        for c in (found if found is not None else candidates(db, track, user=user))
        if c.recording_id not in rejected
    ]
    if not rows:
        return "none"
    p = p or policy(db, user)
    best = rows[0]
    rec = db.get(ExternalRecording, best.recording_id)
    assert rec is not None
    slugs = set(active_types(db, [track.id]).get(track.id, []))
    mode = p.automatic_mode(slugs, detect.parse(rec.title).slugs - _PLAIN)
    if mode in ("disabled", "suggest"):
        return mode
    confirmed = record.confirmed_by_id is not None and record.candidate_recording_id == rec.id
    confidence = 1.0 if confirmed else float(best.confidence or 0)
    if not confirmed and (
        record.identity_source in (None, "none") or confidence < engine.config(db).min_confidence_floor
    ):
        return "uncertain"  # the original isn't established: never acted on automatically
    existing = db.scalar(
        select(WishlistItem).where(WishlistItem.user_id == user.id, WishlistItem.recording_id == rec.id)
    )
    if mode == "ask":
        if existing is not None:
            return "known"
        asked = db.scalar(select(Notification.id).where(Notification.user_id == user.id,
                                                        Notification.data["kind"].astext == "original",
                                                        Notification.data["recording_id"].astext == str(rec.id)))  # fmt: skip
        if asked is None:
            from sonara.services import notifications

            notifications.notify(db, user.id, "imports", f"The original of “{track.title}” isn't in your library",
                                 f"“{rec.title}” by {', '.join(rec.artists)}. Add it to your wishlist or get it from the track page.",
                                 data={"kind": "original", "track_id": str(track.id), "recording_id": str(rec.id)})  # fmt: skip
        return "asked"
    if existing is not None and existing.status == "dismissed":
        return "known"
    item = existing or wishlist.add(
        db, user, recording_id=rec.id, origin="original", related_track_id=track.id
    )
    if (mode == "auto" and confidence >= p.min_confidence and p.can_acquire and item.download_job_id is None
            and item.status in ("interested", "source_available") and room(db, user, p) > 0):  # fmt: skip
        try:
            wishlist.acquire(db, user, item, automatic=True)
            missing.refresh(db, record)
            return "acquiring"
        except Exception as exc:
            item.message = str(exc)[:500]
    missing.refresh(db, record)
    return "known" if existing is not None else "wishlisted"


def _users_tracks(db: Session, user: User) -> set[uuid.UUID]:
    """Tracks someone cares about: played, liked, rated, or in their playlists."""
    from sonara.models import Favorite

    played = set(db.scalars(select(UserTrackStatistics.track_id).where(UserTrackStatistics.user_id == user.id,
                                                                       UserTrackStatistics.play_count > 0)))  # fmt: skip
    liked = set(
        db.scalars(
            select(Favorite.entity_id).where(Favorite.user_id == user.id, Favorite.entity_type == "track")
        )
    )
    listed = set(db.scalars(select(PlaylistEntry.track_id).join(Playlist, Playlist.id == PlaylistEntry.playlist_id)
                            .where(Playlist.owner_id == user.id, PlaylistEntry.track_id.is_not(None))))  # fmt: skip
    return {t for t in played | liked | listed if t is not None}


def run(*, limit: int | None = None) -> dict[str, int]:
    """Scheduled: bring the missing-original records up to date, search originals for the versions searched
    longest ago (``originals_per_run`` of them), then apply people's preferences."""
    from sonara.db.session import session_scope
    from sonara.services.external_discovery import missing

    counts = {"searched": 0, "found": 0, "applied": 0}
    with session_scope() as db:
        cfg = engine.config(db)
        if not cfg.enabled or not cfg.originals_enabled:
            return {"disabled": 1}
        counts.update(missing.reconcile(db))
        todo = missing.due(db, limit or cfg.originals_per_run)
    for track_id in todo:
        with session_scope() as db:
            track = db.get(Track, track_id)
            if track is None:
                continue
            try:
                with db.begin_nested():
                    found = search(db, track)
            except Exception:
                logger.exception("original search failed", extra={"track_id": str(track_id)})
                missing.searched(db, track_id)  # try again after the others
                continue
            counts["searched"] += 1
            counts["found"] += bool(found)
    with session_scope() as db:
        users = list(db.scalars(select(User).where(User.is_active.is_(True), User.kind == "person")))
        skip = automatic_tracks(db)
        for user in users:
            p = policy(db, user)
            if not p.any_automatic:
                continue
            mine = _users_tracks(db, user) - skip
            ids = list(db.scalars(select(MissingOriginalRecord.track_id).where(
                MissingOriginalRecord.track_id.in_(mine),
                MissingOriginalRecord.status.in_(("candidate", "wishlisted"))))) if mine else []  # fmt: skip
            for track_id in ids:
                track = db.get(Track, track_id)
                if track is not None and apply(db, user, track, p=p) not in (
                    "none",
                    "suggest",
                    "disabled",
                    "known",
                    "uncertain",
                ):
                    counts["applied"] += 1
    return counts
