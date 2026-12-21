"""Recording versions and relationships: detection, review, compositions and credits (Phase 18).

Detection runs in the background for new and changed tracks (``versions.detect``) and on request. It reads the
title, the source title, version tags and (when enrichment is on) MusicBrainz relationships, then looks for other
versions with the same base title. Candidates are scored from evidence — the same performing artist, the
original artist named in the title, a MusicBrainz work, a tempo- and pitch-consistent speed change, a fingerprint
match — and a recording that only shares a title with a song by someone else is never linked on that alone
(unless it says it is a cover, and then only as a suggestion). Confident links are applied (``auto_confirm``),
uncertain ones wait for review (``review_floor``), and a person's decisions — confirmations, rejections, edits —
are never undone by detection.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    AudioFeatures,
    AudioFile,
    AudioFingerprint,
    Composition,
    CompositionArtist,
    CompositionGenre,
    Genre,
    MetadataLock,
    RecordingArtistCredit,
    RecordingRelationship,
    RecordingRelationshipReview,
    RecordingSimilarityScore,
    RecordingVersionAssignment,
    RecordingVersionType,
    Track,
    User,
)
from sonara.services.library.text import fold
from sonara.services.vault import revisions_metadata
from sonara.services.versions import detect
from sonara.services.versions import events as version_events

logger = logging.getLogger(__name__)
_LINK_FIELDS = ("relationships", "credits")  # confirming a derivation may add performance credits

CREDIT_ROLES = ("original_artist", "performer", "cover_artist", "remixer", "editor", "producer", "featured",
                "composer", "songwriter", "arranger", "uploader", "source_channel")  # fmt: skip
COMPOSITION_ROLES = ("original_artist", "composer", "songwriter", "lyricist", "arranger")
CATEGORIES = ("original", "edit", "performance", "arrangement", "derivative", "release", "other")
# Types whose recordings are made from another recording (so they get a ``derived_from`` link to it).
DERIVED_CATEGORIES = ("edit", "release", "derivative")
INDEPENDENT_CATEGORIES = ("performance", "arrangement")
SPEED_TYPES = {"nightcore", "daycore", "sped_up", "slowed", "slowed_reverb"}
_PITCH = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
# Phase 33: evidence that doesn't come from text (titles, tags, artist names). A link needs at least one of these
# (or a person) to be confirmed automatically; text alone stays a suggestion (spec §48.6).
INDEPENDENT_EVIDENCE = ("fingerprint", "tempo", "audio", "isrc", "musicbrainz_recording")
STRONG_EVIDENCE = ("same_artist", "original_artist_named", *INDEPENDENT_EVIDENCE)
# Where automatic version types come from; ``audio`` types are proposed by relate(), ``module`` ones by modules.
DETECTED_ORIGINS = ("title", "source_title", "tags", "musicbrainz", "provider")
# Sources that can only suggest a version type, never confirm it.
WEAK_ORIGINS = ("provider", "audio")


def config(db: Session) -> Any:
    from sonara.services.settings import VersionSettings, get_group

    return get_group(db, "versions", VersionSettings)


# --- version types --------------------------------------------------------------------------------------------


def types_map(db: Session) -> dict[str, RecordingVersionType]:
    return {t.slug: t for t in db.scalars(select(RecordingVersionType))}


def list_types(db: Session) -> list[tuple[RecordingVersionType, int]]:
    counts = dict(db.execute(
        select(RecordingVersionAssignment.version_slug, func.count())
        .where(RecordingVersionAssignment.status != "rejected")
        .group_by(RecordingVersionAssignment.version_slug)
    ).all())  # fmt: skip
    types = sorted(db.scalars(select(RecordingVersionType)), key=lambda t: (t.position, t.name.casefold()))
    return [(t, int(counts.get(t.slug, 0))) for t in types]


def _slug(value: str) -> str:
    import re

    slug = re.sub(r"[^a-z0-9]+", "_", fold(value)).strip("_")[:32]
    if not slug:
        raise ValidationFailed({"slug": ["use letters and numbers"]})
    return slug


def _keywords(values: list[str] | None) -> list[str]:
    try:
        return detect.clean_keywords(values or [])
    except ValueError as exc:
        raise ValidationFailed({"keywords": [str(exc)]}) from exc


def create_type(db: Session, user: User | None, *, slug: str | None, name: str, description: str | None,
                category: str, same_performance: bool, module_id: str | None = None,
                keywords: list[str] | None = None) -> RecordingVersionType:  # fmt: skip
    value = _slug(slug or name)
    if db.get(RecordingVersionType, value) is not None:
        raise ValidationFailed({"slug": ["a version type with this name already exists"]})
    if category not in CATEGORIES:
        raise ValidationFailed({"category": [f"one of {', '.join(CATEGORIES)}"]})
    row = RecordingVersionType(slug=value, name=name.strip()[:60], description=(description or None),
                               category=category, same_performance=same_performance, builtin=False, position=1000,
                               module_id=module_id, created_by_id=user.id if user else None,
                               keywords=_keywords(keywords))  # fmt: skip
    db.add(row)
    db.flush()
    if row.keywords:
        _redetect_keywords(db, row.keywords)
    return row


def _redetect_keywords(db: Session, keywords: list[str]) -> None:
    """Titles that mention new keywords get their versions detected again (bounded to the first 5000 matches)."""
    pattern = detect.keyword_pattern(keywords)
    if pattern is None:
        return
    likes = [Track.title.ilike(f"%{k}%") for k in keywords] + [
        Track.source_title.ilike(f"%{k}%") for k in keywords
    ]
    ids = [t for t, title, source in db.execute(select(Track.id, Track.title, Track.source_title).where(or_(*likes))
                                               .limit(5000))
           if pattern.search(title or "") or pattern.search(source or "")]  # fmt: skip
    request_detection(db, ids)


def detection_rules(types: dict[str, RecordingVersionType]) -> detect.Rules:
    """Keyword rules of the active custom and module types (built-in types have their own patterns)."""
    return detect.keyword_rules([(t.slug, t.keywords) for t in types.values() if t.keywords and t.active])


def get_type(db: Session, slug: str) -> RecordingVersionType:
    row = db.get(RecordingVersionType, slug)
    if row is None:
        raise NotFound("Version type not found.")
    return row


def update_type(db: Session, slug: str, fields: dict[str, Any]) -> RecordingVersionType:
    row = get_type(db, slug)
    if row.module_id is not None and set(fields) - {"browsable"}:
        raise Conflict("This type belongs to a module: the module names it; you can hide it from browsing.")
    if fields.get("name"):
        row.name = str(fields["name"]).strip()[:60]
    if "description" in fields:
        row.description = fields["description"] or None
    if "browsable" in fields and fields["browsable"] is not None:
        row.browsable = bool(fields["browsable"])
    if not row.builtin:
        if fields.get("category") is not None:
            if fields["category"] not in CATEGORIES:
                raise ValidationFailed({"category": [f"one of {', '.join(CATEGORIES)}"]})
            row.category = fields["category"]
        if fields.get("same_performance") is not None:
            row.same_performance = bool(fields["same_performance"])
        if fields.get("keywords") is not None:
            added = [
                k
                for k in _keywords(fields["keywords"])
                if k.casefold() not in {x.casefold() for x in row.keywords}
            ]
            removed = bool(
                set(map(str.casefold, row.keywords)) - set(map(str.casefold, _keywords(fields["keywords"])))
            )
            row.keywords = _keywords(fields["keywords"])
            if added:
                _redetect_keywords(db, added)
            if removed:  # recordings detected by a removed keyword lose the type on their next detection
                request_detection(db, list(db.scalars(select(RecordingVersionAssignment.track_id).where(
                    RecordingVersionAssignment.version_slug == row.slug,
                    RecordingVersionAssignment.origin.in_(DETECTED_ORIGINS)).limit(5000))))  # fmt: skip
    elif fields.get("keywords"):
        raise ValidationFailed({"keywords": ["built-in types have their own patterns"]})
    db.flush()
    return row


def delete_type(db: Session, slug: str) -> None:
    row = get_type(db, slug)
    if row.builtin:
        raise Conflict("Built-in version types can't be deleted; hide them from browsing instead.")
    if row.module_id is not None and row.active:
        raise Conflict(
            "This type belongs to a module that is switched on; switch the module off or remove it first."
        )
    db.delete(row)  # assignments go with it; recordings stay
    db.flush()


# --- reads used by track listings -----------------------------------------------------------------------------


def active_types(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
    """Version types of each track that weren't rejected (confirmed first)."""
    if not track_ids:
        return {}
    from sonara.core.sql import in_values

    out: dict[uuid.UUID, list[str]] = defaultdict(list)
    for track_id, slug in db.execute(
        select(RecordingVersionAssignment.track_id, RecordingVersionAssignment.version_slug)
        .where(in_values(RecordingVersionAssignment.track_id, track_ids), RecordingVersionAssignment.status != "rejected")
        .order_by(RecordingVersionAssignment.status, RecordingVersionAssignment.version_slug)
    ):  # fmt: skip
        out[track_id].append(slug)
    return dict(out)


def known_types(db: Session, tracks: list[Track]) -> dict[uuid.UUID, list[str]]:
    """Version types of recordings, including what their titles say when detection hasn't run on them yet
    (a person's rejections still win)."""
    ids = [t.id for t in tracks]
    active = active_types(db, ids)
    rejected: dict[uuid.UUID, set[str]] = defaultdict(set)
    for track_id, slug in db.execute(select(RecordingVersionAssignment.track_id, RecordingVersionAssignment.version_slug)
                                     .where(RecordingVersionAssignment.track_id.in_(ids),
                                            RecordingVersionAssignment.status == "rejected")):  # fmt: skip
        rejected[track_id].add(slug)
    out: dict[uuid.UUID, list[str]] = {}
    for track in tracks:
        kinds = set(active.get(track.id, []))
        if track.versions_checked_at is None:
            kinds |= detect.parse(track.title).slugs | (
                detect.parse(track.source_title).slugs if track.source_title else set()
            )
        out[track.id] = sorted(kinds - rejected[track.id])
    return out


def primary_compositions(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
    """The composition each track performs (confirmed links first, then the most confident suggestion)."""
    if not track_ids:
        return {}
    from sonara.core.sql import in_values

    out: dict[uuid.UUID, uuid.UUID] = {}
    rows = db.execute(
        select(RecordingRelationship.track_id, RecordingRelationship.composition_id)
        .where(in_values(RecordingRelationship.track_id, track_ids), RecordingRelationship.kind == "recording_of",
               RecordingRelationship.status != "rejected")
        .order_by(RecordingRelationship.track_id, (RecordingRelationship.status != "confirmed"),
                  RecordingRelationship.confidence.desc())
    )  # fmt: skip
    for track_id, composition_id in rows:
        if track_id not in out and composition_id is not None:
            out[track_id] = composition_id
    return out


# --- detection ------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Summary:
    types: list[str]
    credits: int
    relationships: int


def _source_title(track: Track) -> str | None:
    return track.source_title


def _tags(track: Track) -> dict[str, Any]:
    audio = track.primary_audio_file
    return dict(audio.tags_raw or {}) if audio is not None else {}


def _entry(
    origin: str, confidence: float, evidence: str | None, module_id: str | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {"origin": origin, "confidence": round(float(confidence), 3)}
    if evidence:
        out["evidence"] = evidence[:300]
    if module_id:
        out["module_id"] = module_id
    return out


def _row_sources(row: RecordingVersionAssignment) -> list[dict[str, Any]]:
    """A row's sources (rows from before Phase 33 that have none count their one known source)."""
    if row.sources:
        return [dict(e) for e in row.sources if isinstance(e, dict) and e.get("origin")]
    if row.origin == "user":
        return []
    return [_entry(row.origin, row.confidence, row.evidence, row.module_id)]


def apply_sources(db: Session, track_id: uuid.UUID, slug: str, entries: list[dict[str, Any]], *,
                  replaces: Any, cfg: Any, row: RecordingVersionAssignment | None = None,
                  lookup: bool = True) -> RecordingVersionAssignment | None:  # fmt: skip
    """Merge one writer's evidence for a version type into the assignment (every agreeing source is kept, best
    first). ``replaces(entry)`` says which of the stored entries belong to this writer (they're replaced by
    ``entries``). A person's decision (origin ``user``, or rejected) is never changed. A row left without sources is
    removed; one whose only sources are weak (Last.fm tags, audio) or below ``type_auto_confirm`` is a suggestion."""
    if row is None and lookup:
        row = db.get(RecordingVersionAssignment, (track_id, slug))
    if row is not None and (row.origin == "user" or row.status == "rejected"):
        return row
    kept = [e for e in (_row_sources(row) if row is not None else []) if not replaces(e)]
    best_per: dict[tuple[str, str | None], dict[str, Any]] = {}
    for e in [*kept, *entries]:
        key = (str(e["origin"]), e.get("module_id"))
        if key not in best_per or float(e["confidence"]) > float(best_per[key]["confidence"]):
            best_per[key] = e
    merged = sorted(best_per.values(), key=lambda e: -float(e["confidence"]))
    if not merged:
        if row is not None:
            db.delete(row)
        return None
    best = merged[0]
    confident = any(float(e["confidence"]) >= cfg.type_auto_confirm and e["origin"] not in WEAK_ORIGINS
                    for e in merged)  # fmt: skip
    module = next((e.get("module_id") for e in merged if e.get("module_id")), None)
    if row is None:
        row = RecordingVersionAssignment(track_id=track_id, version_slug=slug,
                                         status="confirmed" if confident else "suggested", origin=best["origin"],
                                         confidence=float(best["confidence"]), evidence=best.get("evidence"),
                                         sources=merged, module_id=module)  # fmt: skip
        db.add(row)
    else:
        row.sources, row.origin, row.confidence = merged, best["origin"], float(best["confidence"])
        row.evidence, row.module_id = best.get("evidence"), module
        row.status = "confirmed" if confident else "suggested"
    return row


def _upsert_types(db: Session, track: Track, found: list[detect.Detection], cfg: Any,
                  known: dict[str, RecordingVersionType] | None = None, *,
                  refreshed: tuple[str, ...] = ("title", "source_title", "tags", "provider")) -> None:  # fmt: skip
    """Store what detection found. ``refreshed``: the origins this run looked at; their old entries are replaced (an
    origin that wasn't looked at, such as MusicBrainz without the network, keeps its entries)."""
    known = known if known is not None else types_map(db)
    rows = {r.version_slug: r for r in db.scalars(select(RecordingVersionAssignment)
                                                  .where(RecordingVersionAssignment.track_id == track.id))}  # fmt: skip
    entries: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in found:
        kind = known.get(d.slug)
        if kind is not None and kind.active:
            entries[d.slug].append(_entry(d.origin, d.confidence, d.evidence))
    # Assignments of inactive types (a module that's switched off) are kept as they are until it's back.
    for slug in set(entries) | {s for s in rows if s in known and known[s].active}:
        apply_sources(db, track.id, slug, entries.get(slug, []), cfg=cfg, row=rows.get(slug), lookup=False,
                      replaces=lambda e: e.get("origin") in refreshed)  # fmt: skip
    db.flush()


def _locked(db: Session, track_id: uuid.UUID, field: str) -> bool:
    return db.get(MetadataLock, ("track", track_id, field)) is not None


def _artist_id(db: Session, name: str) -> uuid.UUID | None:
    return db.scalar(select(Artist.id).where(Artist.name_normalized == fold(name)).limit(1))


# Where automatic credits come from, and how much each source is trusted. Detection refreshes and prunes only the
# origins it checked again (MusicBrainz only in a pass that reached it); ``user``, ``source`` (what an upload said)
# and ``derived`` (an edit keeping its original's performers) credits are never pruned by detection.
CREDIT_ORIGINS = {"title": detect.TITLE, "source_title": detect.SOURCE, "tags": detect.TAGS,
                  "musicbrainz": detect.MUSICBRAINZ}  # fmt: skip


@dataclass(frozen=True, slots=True)
class FoundCredit:
    """A credit hint with where it was found."""

    hint: detect.CreditHint
    origin: str  # one of CREDIT_ORIGINS

    @property
    def confidence(self) -> float:
        return CREDIT_ORIGINS.get(self.origin, 0.5)


def _add_credit(db: Session, track_id: uuid.UUID, name: str, role: str, origin: str, *,
                artist_id: uuid.UUID | None = None, verified: bool = False, confidence: float | None = None,
                evidence: str | None = None) -> bool:  # fmt: skip
    name = name.strip()[:500]
    if not name or role not in CREDIT_ROLES:
        return False
    exists = db.scalar(select(RecordingArtistCredit.id).where(
        RecordingArtistCredit.track_id == track_id, RecordingArtistCredit.role == role,
        func.lower(RecordingArtistCredit.name) == name.lower()))  # fmt: skip
    if exists is not None:
        return False
    if confidence is None:
        confidence = 1.0 if verified or origin == "user" else CREDIT_ORIGINS.get(origin, 0.75)
    db.add(RecordingArtistCredit(track_id=track_id, name=name, role=role, origin=origin, verified=verified,
                                 confidence=round(confidence, 3), evidence=evidence[:300] if evidence else None,
                                 artist_id=artist_id or _artist_id(db, name)))  # fmt: skip
    return True


def _upsert_credits(db: Session, track: Track, found: list[FoundCredit], checked: set[str]) -> int:
    """Refresh a recording's automatic credits from what this pass found. ``checked`` are the origins this pass looked
    at again: their credits that weren't found again go. A credit found again keeps the stronger origin unless its
    own origin was checked (then it takes what was found now)."""
    if _locked(db, track.id, "credits"):
        return 0
    wanted: dict[tuple[str, str], FoundCredit] = {}
    for item in found:
        key = (item.hint.role, item.hint.name.strip()[:500].lower())
        if (
            key[1]
            and item.hint.role in CREDIT_ROLES
            and (key not in wanted or item.confidence > wanted[key].confidence)
        ):
            wanted[key] = item
    existing = {(c.role, c.name.lower()): c for c in db.scalars(
        select(RecordingArtistCredit).where(RecordingArtistCredit.track_id == track.id))}  # fmt: skip
    for key, credit in existing.items():
        match = wanted.get(key)
        if credit.origin not in CREDIT_ORIGINS:
            continue  # a person's, an upload's or an edit's credit: never changed by detection
        if match is None:
            if credit.origin in checked:
                db.delete(credit)
        elif credit.origin in checked or match.confidence >= credit.confidence:
            credit.origin, credit.confidence = match.origin, round(match.confidence, 3)
            credit.evidence = match.hint.evidence[:300] or None
    added = sum(_add_credit(db, track.id, item.hint.name, item.hint.role, item.origin, confidence=item.confidence,
                            evidence=item.hint.evidence) for key, item in wanted.items() if key not in existing)  # fmt: skip
    db.flush()
    return added


def _provider_detections(db: Session, track: Track) -> list[detect.Detection]:
    """Last.fm tags of the recording itself (not artist tags) as weak evidence (Phase 33)."""
    from sonara.models import TrackSource

    values = db.scalar(select(TrackSource.values).where(TrackSource.track_id == track.id,
                                                        TrackSource.source == "lastfm"))  # fmt: skip
    if not isinstance(values, dict) or values.get("tag_scope") not in (None, "track"):
        return []
    return detect.from_provider_tags([str(t) for t in values.get("tags") or []][:30])


def _description_hints(track: Track) -> list[detect.CreditHint]:
    """The original artist an edit upload's description names ("Original: Artist - Song"), read again on each
    detection from the kept source description (Phase 33)."""
    if not track.source_title or not track.source_description:
        return []
    from sonara.services.versions import upload_source

    found = upload_source.from_upload(track.source_title, track.source_description, None)
    if found is None or not found.artist or found.evidence != "description":
        return []
    return [detect.CreditHint(found.artist, "original_artist", "source description")]


def detect_track(db: Session, track: Track, *, cfg: Any | None = None, network: bool = False,
                 audio: Any | None = None) -> Summary:  # fmt: skip
    """Detect version types, credits and relationships of one track (local evidence; MusicBrainz with
    ``network``; tempo- and pitch-adjusted audio comparisons with an ``audio`` budget, in the background pass).
    Safe to run again: it only refreshes automatic results."""
    cfg = cfg or config(db)
    watch = _watching_originals(db)
    was_missing = watch and _original_missing(db, track) is not None
    before = version_events.snapshot(db, track)
    known = types_map(db)
    extra = detection_rules(known)
    found: list[detect.Detection] = []
    hints: list[FoundCredit] = []
    checked = {"title", "source_title", "tags"}  # the credit origins this pass looks at again
    parsed = detect.parse(track.title, origin="title", extra=extra)
    found += parsed.versions
    hints += [FoundCredit(h, "title") for h in parsed.credits]
    if track.source_title and track.source_title != track.title:
        source = detect.parse(track.source_title, origin="source_title", extra=extra)
        found += source.versions
        hints += [FoundCredit(h, "source_title") for h in source.credits]
    tagged = detect.from_tags(_tags(track), extra=extra)
    found += tagged.versions
    hints += [FoundCredit(h, "tags") for h in tagged.credits]
    found += _provider_detections(db, track)
    hints += [
        FoundCredit(h, "source_title") for h in _description_hints(track)
    ]  # read again from the description
    refreshed: tuple[str, ...] = ("title", "source_title", "tags", "provider")
    if network and cfg.use_musicbrainz and track.musicbrainz_recording_id:
        mb = musicbrainz_relations(db, track)
        found += mb.versions
        hints += [FoundCredit(h, "musicbrainz") for h in mb.credits]
        if mb.ok:  # MusicBrainz answered: its types and credits that are gone can go
            checked.add("musicbrainz")
            refreshed = (*refreshed, "musicbrainz")
    track.title_key = parsed.key or None
    _upsert_types(db, track, found, cfg, known, refreshed=refreshed)
    credits = _upsert_credits(db, track, hints, checked)
    relationships = relate(db, track, cfg, audio=audio)
    _suggest_type_genres(db, track)
    if audio is None or track.id not in audio.deferred:
        track.versions_checked_at = utcnow()  # deferred audio comparisons keep it due for the next pass
    db.flush()
    if watch and not was_missing:
        _announce_original_missing(db, track)
    version_events.after_detection(db, track, before)
    return Summary(types=sorted({d.slug for d in found}), credits=credits, relationships=relationships)


# --- events for Sonara Flow (and modules) ----------------------------------------------------------------------


def _watching_originals(db: Session) -> bool:
    from sonara.services import hooks

    return hooks.wanted(db, "track.original_missing")


def _original_missing(db: Session, track: Track) -> dict[str, Any] | None:
    """What's known about a version's original when it isn't in the library; ``None`` otherwise."""
    from sonara.services.versions import views

    info = views.track_versions(db, track)
    if not info.original_missing:
        return None
    return {"original_title": info.original_title, "original_artist": info.original_artist,
            "version_types": sorted(a.version_slug for a in info.types if a.status != "rejected")}  # fmt: skip


def _announce_original_missing(db: Session, track: Track) -> None:
    """``track.original_missing`` when a recording just became a version whose original isn't in the library."""
    info = _original_missing(db, track)
    if info is not None:
        from sonara.services import hooks

        hooks.emit(db, "track.original_missing", {"track_id": str(track.id), **info})


def _announce_relationship(db: Session, row: RecordingRelationship) -> None:
    """``track.alternative_discovered``: a recording was linked to another recording of the same song."""
    from sonara.services import hooks

    version_events.relationship_created(db, row)
    original = row.related_track_id
    if original is None and row.composition_id is not None:
        composition = db.get(Composition, row.composition_id)
        original = composition.original_track_id if composition is not None else None
        if original == row.track_id:
            return  # the composition's own original recording: not an alternative of anything
    hooks.emit(db, "track.alternative_discovered", {
        "track_id": str(row.track_id), "kind": row.kind,
        "original_track_id": str(original) if original else None,
        "composition_id": str(row.composition_id) if row.composition_id else None, "status": row.status,
        "confidence": row.confidence, "origin": row.origin, "method": row.method,
    })  # fmt: skip


@dataclass(slots=True)
class MbResult:
    versions: list[detect.Detection]
    credits: list[detect.CreditHint]
    ok: bool = True  # False when MusicBrainz couldn't be read (the credits it gave before are kept then)


def musicbrainz_relations(db: Session, track: Track) -> MbResult:
    """Work links (with cover/live/instrumental attributes), remix/edit links and credits from MusicBrainz.

    The composition with the MusicBrainz work id is used (or created) and linked with high confidence."""
    from sonara.providers.metadata import musicbrainz as mb

    out = MbResult([], [])
    try:
        data = mb.get_json(f"recording/{track.musicbrainz_recording_id}",
                           {"inc": "work-rels+recording-rels+artist-rels+work-level-rels+artist-credits"})  # fmt: skip
    except mb.MusicBrainzError:
        logger.info("MusicBrainz relationships unavailable", extra={"track_id": str(track.id)})
        out.ok = False
        return out
    if not isinstance(data, dict):
        out.ok = False
        return out
    parsed = parse_mb_relations(data)
    for slug in parsed["versions"]:
        out.versions.append(detect.Detection(slug, detect.MUSICBRAINZ, "MusicBrainz", "musicbrainz"))
    for name, role in parsed["credits"]:
        out.credits.append(detect.CreditHint(name, role, "MusicBrainz"))
    for work in parsed["works"]:
        composition = _composition_for_work(db, work)
        _link(db, track.id, composition_id=composition.id, confidence=detect.MUSICBRAINZ, method="musicbrainz",
              evidence={"musicbrainz_work_id": work["id"]}, status="confirmed", origin="musicbrainz")  # fmt: skip
    musicbrainz_parents(db, track, parsed["recordings"])
    return out


def musicbrainz_parents(db: Session, track: Track, links: list[dict[str, str]]) -> int:
    """MusicBrainz says this recording is a remix, an edit, a DJ-mix or a mash-up of other recordings: each of them that
    is in the library becomes a confirmed ``derived_from`` link (a mash-up gets several). Returns the links made."""
    made = 0
    for link in links:
        try:
            target = uuid.UUID(link["id"])
        except (KeyError, ValueError):
            continue
        parent = db.scalar(select(Track).where(Track.musicbrainz_recording_id == target, Track.id != track.id)
                           .order_by(Track.added_at, Track.id).limit(1))  # fmt: skip
        if parent is None:
            continue
        row = _link(db, track.id, related_track_id=parent.id, confidence=detect.MUSICBRAINZ, method="musicbrainz",
                    evidence={"musicbrainz_link": link.get("type"), "musicbrainz_recording": link["id"]},
                    status="confirmed", origin="musicbrainz")  # fmt: skip
        made += row is not None
    return made


def parse_mb_relations(data: dict[str, Any]) -> dict[str, Any]:
    """Pure parser for a MusicBrainz recording with relationships (unit tested)."""
    versions: set[str] = set()
    credits: list[tuple[str, str]] = []
    works: list[dict[str, Any]] = []
    recordings: list[dict[str, str]] = []
    disambiguation = str(data.get("disambiguation") or "")
    if disambiguation:
        versions |= detect.parse(f"x ({disambiguation})").slugs
    for rel in data.get("relations") or []:
        if not isinstance(rel, dict):
            continue
        rtype, target = rel.get("type"), rel.get("target-type")
        attributes = [str(a) for a in rel.get("attributes") or []]
        if target == "work" and rtype == "performance" and isinstance(rel.get("work"), dict):
            work = rel["work"]
            writers = []
            for wrel in work.get("relations") or []:
                if (
                    isinstance(wrel, dict)
                    and wrel.get("target-type") == "artist"
                    and isinstance(wrel.get("artist"), dict)
                ):
                    role = {"composer": "composer", "lyricist": "lyricist", "writer": "songwriter"}.get(
                        str(wrel.get("type"))
                    )
                    if role:
                        writers.append((str(wrel["artist"].get("name") or ""), role))
            works.append({"id": str(work.get("id")), "title": str(work.get("title") or ""),
                          "iswc": (work.get("iswcs") or [None])[0], "language": work.get("language"),
                          "writers": writers})  # fmt: skip
            versions |= {detect.MB_WORK_ATTRIBUTES[a] for a in attributes if a in detect.MB_WORK_ATTRIBUTES}
            credits += [(name, role if role != "lyricist" else "songwriter") for name, role in writers]
        elif (
            target == "recording" and rtype in detect.MB_RECORDING_LINKS and rel.get("direction") == "forward"
        ):
            # forward: this recording is the remix / edit / DJ-mix / mash-up "of" the target
            versions.add(detect.MB_RECORDING_LINKS[str(rtype)])
            other = rel.get("recording")
            if isinstance(other, dict) and other.get("id"):
                recordings.append(
                    {"id": str(other["id"]), "type": str(rtype), "title": str(other.get("title") or "")}
                )
        elif target == "artist" and isinstance(rel.get("artist"), dict):
            role = {"remixer": "remixer", "producer": "producer", "arranger": "arranger",
                    "orchestrator": "arranger"}.get(str(rtype))  # fmt: skip
            if role:
                credits.append((str(rel["artist"].get("name") or ""), role))
    return {
        "versions": sorted(versions),
        "credits": [c for c in credits if c[0]],
        "works": [w for w in works if w["id"]],
        "recordings": recordings,
    }


def _composition_for_work(db: Session, work: dict[str, Any]) -> Composition:
    try:
        work_id = uuid.UUID(work["id"])
    except ValueError as exc:
        raise ValidationFailed({"work": ["not a MusicBrainz id"]}) from exc
    found = db.scalar(select(Composition).where(Composition.musicbrainz_work_id == work_id))
    if found is not None:
        return found
    title = work.get("title") or "Untitled"
    composition = Composition(title=title[:500], title_normalized=detect.title_key(title), musicbrainz_work_id=work_id,
                              iswc=(work.get("iswc") or None), language=(work.get("language") or None),
                              origin="musicbrainz", verified=True)  # fmt: skip
    db.add(composition)
    db.flush()
    for position, (name, role) in enumerate(work.get("writers") or []):
        if name and role in COMPOSITION_ROLES:
            _composition_artist(db, composition, name, role, position)
    return composition


def _composition_artist(
    db: Session, composition: Composition, name: str, role: str, position: int = 0
) -> None:
    exists = db.scalar(select(CompositionArtist.id).where(CompositionArtist.composition_id == composition.id,
                                                          CompositionArtist.role == role,
                                                          func.lower(CompositionArtist.name) == name.lower()))  # fmt: skip
    if exists is None:
        db.add(CompositionArtist(composition_id=composition.id, name=name[:500], role=role, position=position,
                                 artist_id=_artist_id(db, name)))  # fmt: skip
        db.flush()


# --- relationships --------------------------------------------------------------------------------------------


def _existing(db: Session, track_id: uuid.UUID) -> list[RecordingRelationship]:
    return list(db.scalars(select(RecordingRelationship).where(RecordingRelationship.track_id == track_id)))


def _link(db: Session, track_id: uuid.UUID, *, composition_id: uuid.UUID | None = None,
          related_track_id: uuid.UUID | None = None, confidence: float, method: str, evidence: dict[str, Any],
          status: str, origin: str = "auto") -> RecordingRelationship | None:  # fmt: skip
    """Create or refresh an automatic relationship. Rows a person decided on are left alone."""
    kind = "recording_of" if composition_id is not None else "derived_from"
    query = select(RecordingRelationship).where(RecordingRelationship.track_id == track_id,
                                                RecordingRelationship.kind == kind)  # fmt: skip
    query = (query.where(RecordingRelationship.composition_id == composition_id) if composition_id is not None
             else query.where(RecordingRelationship.related_track_id == related_track_id))  # fmt: skip
    row = db.scalar(query)
    if row is not None:
        if reviewed(row) or row.origin == "user" or row.status == "rejected":
            return row  # a person's decision (still one when the reviewer's account is deleted)
        if row.origin == "discovery" and origin != "discovery":
            # Made when an original arrived or was found (Phase 33): detection may confirm it, never rewrite it
            # (its method keeps it out of _drop_stale).
            if status == "confirmed" and row.status == "suggested":
                row.status = "confirmed"
                db.flush()
            return row
        row.confidence = (
            max(row.confidence, round(confidence, 3)) if row.method == method else round(confidence, 3)
        )
        row.method, row.evidence = method, evidence
        if status == "confirmed" and row.status != "confirmed":
            row.status = "confirmed"
            version_events.established(db, row, "automatic")
        db.flush()
        return row
    if kind == "derived_from":
        assert related_track_id is not None
        if creates_cycle(db, track_id, related_track_id):
            return None
    row = RecordingRelationship(track_id=track_id, kind=kind, composition_id=composition_id,
                                related_track_id=related_track_id, status=status, origin=origin, method=method,
                                confidence=round(confidence, 3), evidence=evidence)  # fmt: skip
    db.add(row)
    db.flush()
    _announce_relationship(db, row)
    return row


def reviewed(row: RecordingRelationship) -> bool:
    """A person looked at this link. ``reviewed_at`` stays when the reviewer's account is deleted (``reviewed_by_id``
    is then null), so both count."""
    return row.reviewed_at is not None or row.reviewed_by_id is not None


def creates_cycle(db: Session, track_id: uuid.UUID, related_track_id: uuid.UUID) -> bool:
    """Would "track derives from related" close a loop (related already derives, directly or not, from track)?"""
    if track_id == related_track_id:
        return True
    found = db.execute(text("""
        WITH RECURSIVE chain(id) AS (
            SELECT related_track_id FROM recording_relationships
             WHERE track_id = :start AND kind = 'derived_from' AND status <> 'rejected'
            UNION
            SELECT r.related_track_id FROM recording_relationships r JOIN chain c ON r.track_id = c.id
             WHERE r.kind = 'derived_from' AND r.status <> 'rejected'
        )
        SELECT 1 FROM chain WHERE id = :target LIMIT 1
    """), {"start": related_track_id, "target": track_id}).first()  # fmt: skip
    return found is not None


def _features(
    db: Session, track_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[float | None, str | None, str | None]]:
    rows = db.execute(
        select(Track.id, AudioFeatures.bpm, AudioFeatures.musical_key, AudioFeatures.mode)
        .join(AudioFeatures, AudioFeatures.audio_file_id == Track.primary_audio_file_id)
        .where(Track.id.in_(track_ids), AudioFeatures.status == "ok")
    ).all()  # fmt: skip
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


def _fingerprints(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, Any]:
    from sonara.services.analysis import fingerprint as fp

    rows = db.execute(
        select(Track.id, AudioFingerprint.fingerprint)
        .join(AudioFile, AudioFile.id == Track.primary_audio_file_id)
        .join(AudioFingerprint, AudioFingerprint.audio_file_id == AudioFile.id)
        .where(Track.id.in_(track_ids), AudioFingerprint.status == "ok")
    ).all()  # fmt: skip
    return {r[0]: fp.unpack(r[1]) for r in rows if r[1]}


def _key_shift(a: str | None, b: str | None, mode_a: str | None, mode_b: str | None) -> float | None:
    if not a or not b or a not in _PITCH or b not in _PITCH or (mode_a and mode_b and mode_a != mode_b):
        return None
    return float((_PITCH.index(a) - _PITCH.index(b)) % 12)


def _similarity(
    db: Session, a: uuid.UUID, b: uuid.UUID, method: str, score: float, details: dict[str, Any]
) -> None:
    from sqlalchemy.dialects.postgresql import insert

    first, second = (a, b) if str(a) < str(b) else (b, a)
    stmt = insert(RecordingSimilarityScore).values(track_a_id=first, track_b_id=second, method=method,
                                                   score=round(score, 4), details=details)  # fmt: skip
    db.execute(stmt.on_conflict_do_update(index_elements=["track_a_id", "track_b_id", "method"],
                                          set_={"score": stmt.excluded.score, "details": stmt.excluded.details,
                                                "computed_at": func.now()}))  # fmt: skip


def _looks_original(slugs: set[str], types: dict[str, RecordingVersionType]) -> bool:
    return all(types[s].category == "original" for s in slugs if s in types) if slugs else True


def _anchored(track: Track) -> tuple[bool, bool]:
    """How firmly a recording is a release of its own: (it has an ISRC or a MusicBrainz recording id, it's on an
    album). Used to tell which of two speed-related recordings is the edit."""
    return bool(track.isrc or track.musicbrainz_recording_id), track.album_id is not None


def _identifier_matches(db: Session, track: Track, exclude: set[uuid.UUID], limit: int = 10) -> list[Track]:
    """Recordings with the same ISRC or MusicBrainz recording id whose title differs (the same recording under another
    title, a translated title, a typo); bounded."""
    conditions = []
    if track.isrc:
        conditions.append(Track.isrc == track.isrc)
    if track.musicbrainz_recording_id:
        conditions.append(Track.musicbrainz_recording_id == track.musicbrainz_recording_id)
    if not conditions:
        return []
    rows = db.scalars(select(Track).where(or_(*conditions), Track.id != track.id).order_by(Track.added_at, Track.id)
                      .limit(limit + len(exclude)))  # fmt: skip
    return [t for t in rows if t.id not in exclude][:limit]


def _audio_candidates(db: Session, track: Track, mine: set[str], types: dict[str, RecordingVersionType],
                      limit: int = 20) -> list[Track]:  # fmt: skip
    """For a same-performance edit whose title matches nothing: recordings by the same artist (or by the original
    artist it credits) with a plausible length, to compare by sound. Bounded; never the whole library."""
    from sonara.models import TrackArtist

    if not mine or not all(types[s].same_performance for s in mine if s in types) or not track.duration_ms:
        return []
    names = {fold(a.name) for a in track.primary_artists}
    names |= {fold(c.name) for c in db.scalars(select(RecordingArtistCredit).where(
        RecordingArtistCredit.track_id == track.id, RecordingArtistCredit.role.in_(("original_artist", "performer"))))}  # fmt: skip
    if not names:
        return []
    artist_ids = list(db.scalars(select(Artist.id).where(Artist.name_normalized.in_(names))))
    if not artist_ids:
        return []
    if mine & detect.FASTER_EDITS:
        low, high = 1.05, 1.6  # the original is longer
    elif mine & detect.SLOWER_EDITS:
        low, high = 0.6, 0.95
    else:
        low, high = 0.9, 1.1
    duration = track.duration_ms
    return list(db.scalars(
        select(Track).join(TrackArtist, TrackArtist.track_id == Track.id)
        .where(TrackArtist.artist_id.in_(artist_ids), TrackArtist.role == "primary", Track.id != track.id,
               Track.duration_ms.between(int(duration * low), int(duration * high)))
        .distinct().order_by(Track.added_at, Track.id).limit(limit)
    ))  # fmt: skip


def _adjusted(db: Session, track: Track, cand: Track, ratios: tuple[float | None, float | None, float | None],
              audio: Any | None) -> dict[str, Any] | None:  # fmt: skip
    """The tempo- or pitch-adjusted audio comparison of ``track`` (as the edit) with ``cand``: the stored result, or
    one run now when a background budget allows. None when there's nothing to compare yet."""
    from sonara.services.versions import audio_match

    found = audio_match.stored(db, track.id, cand.id)
    if found is None:
        plans = audio_match.plans(*ratios)
        if not plans or audio is None:
            return None
        found = audio_match.run(db, track.id, cand.id, plans, audio)
        if found is None:
            return None
    score, details = found
    if details.get("error"):
        return None
    return {
        **{k: v for k, v in details.items() if k in ("transform", "ratio", "semitones", "offset_s")},
        "score": round(score, 3),
        "match": score >= audio_match.MATCH,
    }


def _work_link(db: Session, track: Track, types: dict[str, RecordingVersionType]) -> int:
    """A MusicBrainz work id or ISWC in the file's tags names the composition: link to it (confirmed, origin
    ``tags``), creating it — or giving the recording's automatic composition the identifier — when it's new."""
    work, iswc = detect.work_identifiers(_tags(track))
    if work is None and iswc is None:
        return 0
    target = None
    if work is not None:
        target = db.scalar(select(Composition).where(Composition.musicbrainz_work_id == uuid.UUID(work)))
    if target is None and iswc is not None:
        target = db.scalar(
            select(Composition).where(Composition.iswc == iswc).order_by(Composition.created_at).limit(1)
        )
    if target is None:
        current_id = primary_compositions(db, [track.id]).get(track.id)
        current = db.get(Composition, current_id) if current_id else None
        if (current is not None and current.musicbrainz_work_id is None and current.iswc in (None, iswc)
                and current.origin == "auto"):  # fmt: skip
            current.musicbrainz_work_id = uuid.UUID(work) if work else None
            current.iswc = current.iswc or iswc
            current.origin = "tags"
            target = current
        else:
            parsed = detect.parse(track.title)
            original = _looks_original(set(active_types(db, [track.id]).get(track.id, [])), types)
            lead = track.primary_artists[0].name if track.primary_artists else None
            target = Composition(title=(parsed.base_title or track.title)[:500],
                                 title_normalized=track.title_key or parsed.key or detect.title_key(track.title),
                                 musicbrainz_work_id=uuid.UUID(work) if work else None, iswc=iswc, origin="tags",
                                 original_track_id=track.id if original else None,
                                 original_artist_name=lead if original else None)  # fmt: skip
            db.add(target)
            db.flush()
            if original and lead:
                _composition_artist(db, target, lead, "original_artist")
                _inherit_genres(db, target, track)
    else:
        if target.origin in ("auto", "tags"):  # found by one of the two: this file may know the other
            if work is not None and target.musicbrainz_work_id is None:  # (no composition has it)
                target.musicbrainz_work_id = uuid.UUID(work)
            target.iswc = target.iswc or iswc
        if target.original_track_id is None and _looks_original(
            set(active_types(db, [track.id]).get(track.id, [])), types
        ):
            target.original_track_id = track.id
    db.flush()
    evidence = {"musicbrainz_work_id": work} if work else {}
    if iswc:
        evidence["iswc"] = iswc
    row = _link(db, track.id, composition_id=target.id, confidence=detect.MUSICBRAINZ,
                method="work_id" if work else "iswc", evidence=evidence, status="confirmed", origin="tags")  # fmt: skip
    if row is not None and row.reviewed_by_id is None and row.origin == "auto" and row.status != "rejected":
        row.origin, row.method, row.evidence, row.status = (
            "tags",
            "work_id" if work else "iswc",
            evidence,
            "confirmed",
        )
    db.flush()
    return 1 if row is not None else 0


def _mashup_links(db: Session, track: Track, cfg: Any, mine: set[str], types: dict[str, RecordingVersionType],
                  decided: set[tuple[str, Any]]) -> int:  # fmt: skip
    """A mashup or medley names the songs it combines ("A x B", "A vs. B", "A / B"): suggest a link to each song's
    recording in the library (and to its composition). Never confirmed on the title alone."""
    keep: set[uuid.UUID] = set()
    if mine & {"mashup", "medley"}:
        parts = detect.mashup_parts(track.title) or detect.mashup_parts(track.source_title)
        confidence = min(0.6, cfg.auto_confirm - 0.01)
        for part in parts:
            names = detect.song_of(part)
            for name in names:
                key = detect.title_key(name)
                if not key or key == track.title_key:
                    continue
                rows = list(db.scalars(select(Track).where(Track.title_key == key, Track.id != track.id)
                                       .order_by(Track.added_at, Track.id).limit(cfg.max_title_group)))  # fmt: skip
                kinds = known_types(db, rows)
                originals = [r for r in rows if _looks_original(set(kinds.get(r.id, [])), types)]
                if not originals:
                    continue
                others = {fold(n) for n in names if n != name}
                parent = next(
                    (r for r in originals if others & {fold(a.name) for a in r.primary_artists}), originals[0]
                )
                evidence = {"mashup_title": part[:200], "title": key}
                if ("derived_from", parent.id) not in decided:
                    row = _link(db, track.id, related_track_id=parent.id, confidence=confidence, method="mashup_title",
                                evidence=evidence, status="suggested")  # fmt: skip
                    if row is not None:
                        keep.add(row.id)
                composition = primary_compositions(db, [parent.id]).get(parent.id)
                if composition is not None and ("recording_of", composition) not in decided:
                    row = _link(db, track.id, composition_id=composition, confidence=confidence, method="mashup_title",
                                evidence=evidence, status="suggested")  # fmt: skip
                    if row is not None:
                        keep.add(row.id)
                break
    db.execute(delete(RecordingRelationship).where(
        RecordingRelationship.track_id == track.id, RecordingRelationship.origin == "auto",
        RecordingRelationship.reviewed_by_id.is_(None), RecordingRelationship.method == "mashup_title",
        RecordingRelationship.status != "rejected", RecordingRelationship.id.notin_(keep) if keep else text("true")))  # fmt: skip
    return len(keep)


def _speed_ratios(track: Track, cand: Track, features: dict[uuid.UUID, tuple[float | None, str | None, str | None]]
                  ) -> tuple[float | None, float | None, float | None]:  # fmt: skip
    """(tempo ratio, length ratio, key shift) of ``track`` over ``cand`` from the local analysis and durations."""
    bpm_a, key_a, mode_a = features.get(track.id, (None, None, None))
    bpm_b, key_b, mode_b = features.get(cand.id, (None, None, None))
    ratio_bpm = (bpm_a / bpm_b) if bpm_a and bpm_b else None
    ratio_dur = (track.duration_ms / cand.duration_ms) if track.duration_ms and cand.duration_ms else None
    return ratio_bpm, ratio_dur, _key_shift(key_a, key_b, mode_a, mode_b)


def text_cap(cfg: Any) -> float:
    """The highest score text alone (titles, artist names, tags) can give a link: just below automatic confirmation."""
    return round(float(cfg.auto_confirm) - 0.01, 3)


def relate(db: Session, track: Track, cfg: Any, *, audio: Any | None = None) -> int:
    """Link a recording to its composition and to the recording it was made from, when the evidence allows.

    Candidates are the recordings with the same base title, plus those with the same ISRC or MusicBrainz recording id
    and, for a same-performance edit whose title matches nothing, recordings by its artist with a plausible length.
    Each is scored from evidence; text alone (titles, artist names) is capped below ``auto_confirm``, so a link is
    confirmed automatically only with an independent signal: a fingerprint, a tempo or pitch relation, the audio
    matching after undoing a speed or pitch change, the same ISRC or MusicBrainz recording, or a person."""
    if not track.title_key:
        return 0
    types = types_map(db)
    mine = set(active_types(db, [track.id]).get(track.id, []))
    # what the recording says it is, not counting types only the audio suggested (they're re-checked below)
    declared = mine - set(db.scalars(select(RecordingVersionAssignment.version_slug).where(
        RecordingVersionAssignment.track_id == track.id, RecordingVersionAssignment.origin == "audio")))  # fmt: skip
    existing = _existing(db, track.id)
    decided = {(r.kind, r.composition_id or r.related_track_id) for r in existing
               if r.status == "rejected" or r.reviewed_by_id is not None or r.origin == "user"}  # fmt: skip
    made = _work_link(db, track, types)
    made += _mashup_links(db, track, cfg, mine, types, decided)
    if made:
        existing = _existing(db, track.id)
    if any(r.kind == "recording_of" and r.status == "confirmed" and r.origin in ("user", "musicbrainz", "tags")
           for r in existing):  # fmt: skip
        return made  # a person, MusicBrainz or the file's own work id already said which work this is
    # (by id too: one scan adds songs in the same moment, and which of two equal ones comes first must not change, or a
    # refused link comes back as one to the other song)
    by_title = list(db.scalars(select(Track).where(Track.title_key == track.title_key, Track.id != track.id)
                               .order_by(Track.added_at, Track.id).limit(cfg.max_title_group + 1)))  # fmt: skip
    generic = len(by_title) > cfg.max_title_group
    titled = {c.id for c in by_title}
    candidates = by_title + _identifier_matches(db, track, titled)
    found_by: dict[uuid.UUID, str] = {c.id: "isrc" for c in candidates if c.id not in titled}
    if not candidates:
        candidates = _audio_candidates(db, track, mine, types)
        found_by = {c.id: "audio" for c in candidates}
    if not candidates:
        _drop_stale(db, track, keep=set())
        return made
    ids = [c.id for c in candidates]
    their_types = known_types(db, candidates)
    if _looks_original(mine, types):
        # An original links to other originals only (album and single releases of the same song). Versions find
        # their original themselves: ask the ones that have no composition yet to look again.
        linked = set(primary_compositions(db, ids))
        waiting = [c.id for c in candidates if c.id not in linked
                   and not _looks_original(set(their_types.get(c.id, [])), types)]  # fmt: skip
        request_detection(db, waiting)
        candidates = [c for c in candidates if _looks_original(set(their_types.get(c.id, [])), types)]
        if not candidates:
            _drop_stale(db, track, keep=set())
            return made
    features = _features(db, [track.id, *ids]) if (mine & SPEED_TYPES or cfg.tempo_detection) else {}
    prints = _fingerprints(db, [track.id, *ids])
    my_artists = {fold(a.name) for a in track.primary_artists}
    named = {fold(c.name) for c in db.scalars(select(RecordingArtistCredit).where(
        RecordingArtistCredit.track_id == track.id, RecordingArtistCredit.role == "original_artist"))}  # fmt: skip
    independent = any(types[s].category in INDEPENDENT_CATEGORIES for s in mine if s in types)
    same_performance = all(types[s].same_performance for s in mine if s in types)
    same_kinds = {t for t, v in types.items() if v.same_performance}
    audio_types: dict[str, dict[str, Any]] = {}

    scored: list[tuple[float, Track, dict[str, Any], bool]] = []
    for cand in candidates:
        theirs = set(their_types.get(cand.id, []))
        their_artists = {fold(a.name) for a in cand.primary_artists}
        theirs_independent = any(types[s].category in INDEPENDENT_CATEGORIES for s in theirs if s in types)
        if cand.id in found_by:
            evidence: dict[str, Any] = {"found_by": found_by[cand.id]}
            score = 0.3
        else:
            evidence = {"title": track.title_key}
            score = 0.45
        if my_artists & their_artists:
            score += 0.3
            evidence["same_artist"] = True
        if named & their_artists:
            score += 0.4
            evidence["original_artist_named"] = sorted(named & their_artists)
        if track.isrc and cand.isrc == track.isrc:
            score += 0.45
            evidence["isrc"] = track.isrc
        if track.musicbrainz_recording_id and cand.musicbrainz_recording_id == track.musicbrainz_recording_id:
            score += 0.45
            evidence["musicbrainz_recording"] = str(track.musicbrainz_recording_id)
        ratios = _speed_ratios(track, cand, features)
        speed_related = (mine | theirs) & SPEED_TYPES or not (mine | theirs)
        if (
            speed_related
            and not independent
            and not theirs_independent
            and track.id in features
            and cand.id in features
        ):
            tempo = detect.tempo_relation(*ratios, declared)
            if tempo is not None:
                score += 0.25 * tempo[1]
                evidence["tempo"] = {"kind": tempo[0], "bpm_ratio": ratios[0], "duration_ratio": ratios[1]}
                _similarity(db, track.id, cand.id, "tempo", tempo[1], evidence["tempo"])
        if track.id in prints and cand.id in prints:
            from sonara.services.analysis import fingerprint as fp

            sim, _ = fp.similarity(prints[track.id], prints[cand.id])
            _similarity(db, track.id, cand.id, "fingerprint", sim, {})
            if sim >= 0.85:
                score += 0.3
                evidence["fingerprint"] = round(sim, 3)
        # the candidate is the original or a same-performance edit
        edits_only = not (theirs - {"original"}) - same_kinds
        comparable = (
            cfg.tempo_detection
            and same_performance
            and edits_only
            and not independent
            and not theirs_independent
        )
        if comparable and "fingerprint" not in evidence:
            adjusted = _adjusted(db, track, cand, ratios, audio)
            if adjusted is not None and adjusted["match"]:
                score += 0.45  # the same performance once the speed or pitch change is undone
                evidence["audio"] = adjusted
        kind = (evidence.get("audio") or {}).get("transform")
        speed_evidence = ("audio" in evidence and kind != "pitch") or "tempo" in evidence
        both_originals = _looks_original(mine, types) and _looks_original(theirs, types)
        if speed_evidence and both_originals and _anchored(track) > _anchored(cand):
            # The other one is a speed-changed edit of this release: it links itself to this one (and this one
            # defines the composition), so it's asked to look again rather than being linked from here.
            request_detection(db, [cand.id])
            continue
        if "audio" in evidence or "tempo" in evidence:
            from sonara.services.versions import audio_match

            if kind:
                slug = audio_match.kind_of(
                    audio_match.Transform(kind, float(evidence["audio"].get("ratio") or 1))
                )
            else:
                slug = evidence["tempo"]["kind"]
            # the other one is the release (it has an ISRC or MusicBrainz id, or it's on an album)
            release = _looks_original(theirs, types) and _anchored(cand) > _anchored(track)
            if slug and slug in types and types[slug].active and release and not declared & SPEED_TYPES:
                strength = 0.65 if "audio" in evidence else 0.55
                audio_types[slug] = _entry("audio", strength, f"Compared by sound with “{cand.title}”"[:300])
        if not _looks_original(theirs, types) and _looks_original(mine, types):
            score -= 0.1  # the candidate is itself a version; this one looks like the original
        elif _looks_original(theirs, types) and not _looks_original(mine, types):
            score += 0.05
        if not set(STRONG_EVIDENCE) & set(evidence):
            # Only the title is shared: someone else's song with the same name, unless this says it is a cover
            # (or another independent performance) — then it is worth a look, never more.
            if not independent:
                continue
            score = min(score, cfg.review_floor)
        if not set(INDEPENDENT_EVIDENCE) & set(evidence):
            score = min(score, text_cap(cfg))  # keywords and names alone never confirm a link (spec §48.6)
            evidence["text_only"] = True
        if generic and cand.id in titled:
            score = min(score, 0.6)
        scored.append((min(score, 0.98), cand, evidence, _looks_original(theirs, types)))
    _apply_audio_types(db, track, audio_types, cfg)
    heard = bool(audio_types) and not declared & set(audio_types)  # the type comes from the audio alone
    if audio_types:
        mine |= set(audio_types)
    # Prefer an original; join another version only when it already belongs to a composition (a composition is
    # never made from a version that may still find its original).
    eligible = [s for s in scored if s[0] >= cfg.review_floor]
    originals = [s for s in eligible if s[3]]
    if originals:
        pick = max(originals, key=lambda s: s[0])
    else:
        joined = primary_compositions(db, [s[1].id for s in eligible])
        versions_ok = [s for s in eligible if s[1].id in joined]
        if not versions_ok:
            _drop_stale(db, track, keep=set())
            return made
        pick = max(versions_ok, key=lambda s: s[0])
    score, original, evidence, _ = pick
    status = "confirmed" if score >= cfg.auto_confirm else "suggested"
    composition = _composition_of(db, original, types)
    keep: set[uuid.UUID] = set()
    if ("recording_of", composition.id) not in decided:
        row = _link(db, track.id, composition_id=composition.id, confidence=score, method="title", evidence=evidence,
                    status=status)  # fmt: skip
        if row is not None:
            keep.add(row.id)
            made += 1
    derived = mine and all(types[s].category in DERIVED_CATEGORIES for s in mine if s in types) and \
        "medley" not in mine and _looks_original(set(their_types.get(original.id, [])), types)  # fmt: skip
    if derived and ("derived_from", original.id) not in decided:
        # which of the two is the edit is only inferred when the audio alone says it's one: suggest, don't confirm
        row = _link(db, track.id, related_track_id=original.id, confidence=score, method="title", evidence=evidence,
                    status="suggested" if heard else status)  # fmt: skip
        if row is not None:
            keep.add(row.id)
            made += 1
            if row.status == "confirmed":
                _performance_credits(db, track, original, types, mine)
                _suggest_original_genres(db, track, original, types, mine)
    _drop_stale(db, track, keep=keep)
    return made


def _apply_audio_types(db: Session, track: Track, proposals: dict[str, dict[str, Any]], cfg: Any) -> None:
    """Version types the audio points to (a recording 25 % faster with the pitch raised is a nightcore edit): kept as
    suggestions with origin ``audio`` (Phase 33); ones the audio no longer supports lose that source."""
    current = set(db.scalars(select(RecordingVersionAssignment.version_slug).where(
        RecordingVersionAssignment.track_id == track.id,
        RecordingVersionAssignment.sources.contains([{"origin": "audio"}]))))  # fmt: skip
    for slug in set(proposals) | current:
        apply_sources(db, track.id, slug, [proposals[slug]] if slug in proposals else [], cfg=cfg,
                      replaces=lambda e: e.get("origin") == "audio")  # fmt: skip
    db.flush()


def _composition_of(db: Session, track: Track, types: dict[str, RecordingVersionType]) -> Composition:
    """The composition a recording performs, created from it when it has none (it then defines it)."""
    found = primary_compositions(db, [track.id]).get(track.id)
    if found is not None:
        composition = db.get(Composition, found)
        assert composition is not None
        return composition
    theirs = set(known_types(db, [track]).get(track.id, []))
    parsed = detect.parse(track.title)
    original = _looks_original(theirs, types)
    lead = track.primary_artists[0].name if track.primary_artists else None
    composition = Composition(title=(parsed.base_title or track.title)[:500], title_normalized=track.title_key or parsed.key,
                              origin="auto", original_track_id=track.id if original else None,
                              original_artist_name=lead if original else None)  # fmt: skip
    db.add(composition)
    db.flush()
    if original and lead:
        _composition_artist(db, composition, lead, "original_artist")
        _inherit_genres(db, composition, track)
    _link(db, track.id, composition_id=composition.id, confidence=1.0, method="defines",
          evidence={"defines": True}, status="confirmed")  # fmt: skip
    return composition


def _inherit_genres(db: Session, composition: Composition, track: Track) -> None:
    """A new composition takes the genres of its original recording (they stay editable)."""
    from sonara.services.metadata import genres

    items = genres.track_genres(db, [track.id]).get(track.id, [])
    for genre, _, _ in items[:5]:
        if db.get(CompositionGenre, (composition.id, genre.id)) is None:
            db.add(CompositionGenre(composition_id=composition.id, genre_id=genre.id, source="original_recording",
                                    confidence=0.8))  # fmt: skip
    db.flush()


# Genres a version type implies, by genre key (only genres that exist in the library are suggested; none are created).
TYPE_GENRES: dict[str, tuple[str, ...]] = {"orchestral": ("classical", "orchestral"), "piano": ("classical", "instrumental"),
                                           "music_box": ("instrumental",), "lofi": ("lofi",), "chiptune": ("chiptune",)}  # fmt: skip


def _offer_genres(
    db: Session, track_id: uuid.UUID, genre_ids: list[uuid.UUID], reason: str, evidence: str
) -> None:
    """Add genre suggestions the track doesn't have yet (nothing already accepted, dismissed or suggested)."""
    from sonara.models import TrackGenreSuggestion
    from sonara.services.metadata import genres as genre_service

    have = {g.id for g, _, _ in genre_service.track_genres(db, [track_id]).get(track_id, [])}
    seen = set(
        db.scalars(select(TrackGenreSuggestion.genre_id).where(TrackGenreSuggestion.track_id == track_id))
    )
    for genre_id in dict.fromkeys(genre_ids):
        if genre_id not in have and genre_id not in seen:
            db.add(TrackGenreSuggestion(track_id=track_id, genre_id=genre_id, reason=reason, confidence=0.4,
                                        evidence=evidence[:300]))  # fmt: skip
    db.flush()


def _suggest_type_genres(db: Session, track: Track) -> None:
    """Genres the recording's version types imply (a piano arrangement: Classical or Instrumental; a lo-fi
    adaptation: Lo-fi), as suggestions; pending ones whose type went are withdrawn."""
    from sonara.models import TrackGenreSuggestion
    from sonara.services.metadata.genres import GenreIndex

    slugs = [s for s in active_types(db, [track.id]).get(track.id, []) if s in TYPE_GENRES]
    wanted: dict[uuid.UUID, str] = {}
    if slugs:
        index = GenreIndex.load(db)
        for slug in slugs:
            for key in TYPE_GENRES[slug]:
                genre_id = index.keys.get(key)
                if genre_id is not None:
                    wanted.setdefault(genre_id, slug)
    db.execute(delete(TrackGenreSuggestion).where(
        TrackGenreSuggestion.track_id == track.id, TrackGenreSuggestion.reason == "version_type",
        TrackGenreSuggestion.status == "suggested",
        TrackGenreSuggestion.genre_id.notin_(list(wanted)) if wanted else text("true")))  # fmt: skip
    names = types_map(db)
    for genre_id, slug in wanted.items():
        kind = names.get(slug)
        _offer_genres(
            db, track.id, [genre_id], "version_type", f"It's a {(kind.name if kind else slug).lower()}"
        )


def _suggest_original_genres(db: Session, track: Track, original: Track, types: dict[str, RecordingVersionType],
                             mine: set[str]) -> None:  # fmt: skip
    """A confirmed same-performance edit (nightcore, sped up, remaster…) may share its original's genres: suggest
    them (low confidence; the edit's own genres are never changed)."""
    if not mine or not all(types[s].same_performance for s in mine if s in types):
        return
    from sonara.services.metadata import genres as genre_service

    items = genre_service.track_genres(db, [original.id]).get(original.id, [])
    _offer_genres(
        db,
        track.id,
        [g.id for g, _, _ in items[:5]],
        "original_recording",
        f"Genre of the original recording “{original.title}”",
    )


def genre_suggestions(db: Session, track_id: uuid.UUID) -> list[tuple[Genre, Any]]:
    """Pending genre suggestions of a recording (not ones it already has)."""
    from sonara.models import TrackGenreSuggestion
    from sonara.services.metadata import genres as genre_service

    have = {g.id for g, _, _ in genre_service.track_genres(db, [track_id]).get(track_id, [])}
    rows = db.execute(select(Genre, TrackGenreSuggestion).join(TrackGenreSuggestion, TrackGenreSuggestion.genre_id == Genre.id)
                      .where(TrackGenreSuggestion.track_id == track_id, TrackGenreSuggestion.status == "suggested")
                      .order_by(TrackGenreSuggestion.confidence.desc(), Genre.name)).all()  # fmt: skip
    return [(genre, row) for genre, row in rows if genre.id not in have]


def decide_genre(db: Session, user: User, track: Track, genre_id: uuid.UUID, status: str) -> None:
    """Accept (the genre is added to the track's genres, like an edit in the editor: undoable, and the genres are then
    kept as chosen) or dismiss (never suggested again) a genre suggestion."""
    from sonara.models import TrackGenreSuggestion
    from sonara.services.metadata import editor
    from sonara.services.metadata import genres as genre_service

    row = db.get(TrackGenreSuggestion, (track.id, genre_id))
    if row is None:
        raise NotFound("Genre suggestion not found.")
    if status not in ("accepted", "dismissed"):
        raise ValidationFailed({"status": ["accepted or dismissed"]})
    row.status = status
    if status == "accepted":
        current = [g.id for g, _, _ in genre_service.track_genres(db, [track.id]).get(track.id, [])]
        if genre_id not in current:
            editor.edit_one(
                db,
                user,
                track,
                {"genres": [*current, genre_id][: genre_service.MAX_GENRES_PER_TRACK]},
                [],
                [],
            )
    _review(db, user, "genres", "confirm" if status == "accepted" else "reject", track_id=track.id,
            details={"genre_id": str(genre_id), "reason": row.reason})  # fmt: skip
    db.flush()


def set_source(db: Session, user: User, track: Track, fields: dict[str, Any]) -> Track:
    """Edit where a recording came from (its source title, such as a video title, and the start of the source's
    description). Detection reads them again; the display title doesn't change."""
    if "source_title" in fields:
        value = " ".join(str(fields["source_title"] or "").split())[:500]
        track.source_title = value or None
    if "source_description" in fields:
        value = str(fields["source_description"] or "").strip()[:2000]
        track.source_description = value or None
    track.versions_checked_at = None
    _review(db, user, "source", "edit", track_id=track.id, details={"fields": sorted(fields)})
    _touch(db, track.id)
    db.flush()
    return track


def _performance_credits(db: Session, track: Track, original: Track, types: dict[str, RecordingVersionType],
                         mine: set[str]) -> None:  # fmt: skip
    """A same-performance edit (nightcore, sped up…) keeps the original performers; whoever the file credits
    instead is recorded as the editor, never as a performer."""
    if _locked(db, track.id, "credits") or not all(types[s].same_performance for s in mine if s in types):
        return
    performers = {fold(a.name): a for a in original.primary_artists}
    evidence = f"an edit of {original.title}"
    for artist in original.primary_artists:
        _add_credit(db, track.id, artist.name, "performer", "derived", artist_id=artist.id, confidence=0.8,
                    evidence=evidence)  # fmt: skip
    for artist in track.primary_artists:
        if fold(artist.name) not in performers:
            _add_credit(db, track.id, artist.name, "editor", "derived", artist_id=artist.id, confidence=0.8,
                        evidence=evidence)  # fmt: skip
    db.flush()


def _drop_stale(db: Session, track: Track, *, keep: set[uuid.UUID]) -> None:
    """Remove automatic title-based relationships that the current evidence no longer supports. Reviewed ones stay
    (by ``reviewed_at`` too: the reviewer's account may have been deleted since)."""
    db.execute(delete(RecordingRelationship).where(
        RecordingRelationship.track_id == track.id, RecordingRelationship.origin == "auto",
        RecordingRelationship.reviewed_at.is_(None), RecordingRelationship.reviewed_by_id.is_(None),
        RecordingRelationship.method == "title",
        RecordingRelationship.status != "rejected", RecordingRelationship.id.notin_(keep) if keep else text("true"),
    ))  # fmt: skip


def run_pending(*, max_tracks: int = 2000, budget_s: float = 540.0) -> dict[str, int]:
    """The scheduled pass: detect versions of tracks that are new or changed since the last pass."""
    from sonara.db.session import session_scope

    started = time.monotonic()
    counts = {"tracks": 0, "types": 0, "relationships": 0}
    with session_scope() as db:
        cfg = config(db)
        if not cfg.enabled:
            return {"disabled": 1}
        network = cfg.use_musicbrainz and musicbrainz_enabled(db)
        # Base-title keys first, so every recording of this pass can find the others whatever the order.
        for track_id, title in db.execute(
            select(Track.id, Track.title).where(Track.title_key.is_(None)).limit(50_000)
        ):
            db.execute(update(Track).where(Track.id == track_id).values(title_key=detect.title_key(title) or "",
                                                                         updated_at=Track.updated_at))  # fmt: skip
        db.commit()
        ids = list(
            db.scalars(
                select(Track.id)
                .where(Track.versions_checked_at.is_(None))
                .order_by(Track.id)
                .limit(max_tracks)
            )
        )
        audio = _audio_budget(db, cfg, started + budget_s * 0.8)
    for track_id in ids:
        if time.monotonic() - started > budget_s:
            break
        with session_scope() as db:
            track = db.get(Track, track_id)
            if track is None:
                continue
            try:
                summary = detect_track(db, track, cfg=cfg, network=network, audio=audio)
            except Exception:
                logger.exception("version detection failed", extra={"track_id": str(track_id)})
                db.rollback()
                db.execute(
                    text("UPDATE tracks SET versions_checked_at = now() WHERE id = :id"), {"id": track_id}
                )
                continue
            counts["tracks"] += 1
            counts["types"] += len(summary.types)
            counts["relationships"] += summary.relationships
    with session_scope() as db:
        counts["pruned"] = prune_compositions(db)
    if counts["types"] or counts["relationships"]:
        from sonara.services.discovery.smart import mark_dirty

        with session_scope() as db:
            mark_dirty(db)  # smart playlists with version rules see the new types
    return counts


def _audio_budget(db: Session, cfg: Any, deadline: float) -> Any | None:
    """This pass's budget of tempo- and pitch-adjusted audio comparisons (None when they're off or FFmpeg is missing)."""
    from sonara.services.analysis.service import deferred_roots
    from sonara.services.versions import audio_match

    if not cfg.tempo_detection or cfg.audio_matches_per_run <= 0 or not audio_match.available():
        return None
    return audio_match.Budget(remaining=cfg.audio_matches_per_run, deadline=deadline,
                              blocked=set(deferred_roots(db, "analysis")))  # fmt: skip


def musicbrainz_enabled(db: Session) -> bool:
    from sonara.services.settings import LibrarySettings, get_group

    enrichment = get_group(db, "library", LibrarySettings).enrichment
    return bool(enrichment.enabled and "musicbrainz" in enrichment.providers)


def request_detection(db: Session, track_ids: list[uuid.UUID]) -> None:
    """Mark tracks for the next detection pass (after title edits, imports, enrichment)."""
    if track_ids:
        from sonara.core.sql import in_values

        db.execute(update(Track).where(in_values(Track.id, track_ids))
                   .values(versions_checked_at=None))  # fmt: skip


# --- manual edits ---------------------------------------------------------------------------------------------


def _review(db: Session, user: User | None, subject: str, action: str, *, track_id: uuid.UUID | None = None,
            relationship_id: uuid.UUID | None = None, composition_id: uuid.UUID | None = None,
            details: dict[str, Any] | None = None) -> None:  # fmt: skip
    db.add(RecordingRelationshipReview(track_id=track_id, relationship_id=relationship_id,
                                       composition_id=composition_id, subject=subject, action=action,
                                       details=details or {}, user_id=user.id if user else None))  # fmt: skip


def _touch(db: Session, *track_ids: uuid.UUID | None) -> None:
    """Bump tracks so caches that follow track changes (recommendations, smart playlists) notice."""
    ids = [t for t in track_ids if t is not None]
    if ids:
        from sonara.services.discovery.smart import mark_dirty

        db.execute(update(Track).where(Track.id.in_(ids)).values(updated_at=func.now()))
        mark_dirty(db)


@revisions_metadata.recorded(("version_types",), action="version_types", summary="Version types changed",
                             tracks=lambda a: [a["track"].id])  # fmt: skip
def set_types(db: Session, user: User, track: Track, slugs: list[str]) -> list[str]:
    """Make the confirmed version types of a recording exactly ``slugs``; the rest are rejected."""
    known = types_map(db)
    unknown = [s for s in slugs if s not in known]
    if unknown:
        raise ValidationFailed({"types": [f"unknown version types: {', '.join(unknown)}"]})
    has = set(db.scalars(select(RecordingVersionAssignment.version_slug).where(
        RecordingVersionAssignment.track_id == track.id)))  # fmt: skip
    inactive = [s for s in slugs if not known[s].active and s not in has]
    if inactive:
        raise ValidationFailed(
            {"types": [f"the module behind these types is switched off: {', '.join(inactive)}"]}
        )
    watch = _watching_originals(db)
    was_missing = watch and _original_missing(db, track) is not None
    rows = {r.version_slug: r for r in db.scalars(select(RecordingVersionAssignment)
                                                  .where(RecordingVersionAssignment.track_id == track.id))}  # fmt: skip
    for slug in dict.fromkeys(slugs):
        row = rows.get(slug)
        if row is None:
            db.add(RecordingVersionAssignment(track_id=track.id, version_slug=slug, status="confirmed", origin="user",
                                              confidence=1.0))  # fmt: skip
        else:
            row.status, row.origin, row.confidence = "confirmed", "user", 1.0
    for slug, row in rows.items():
        if slug not in slugs:
            row.status, row.origin = "rejected", "user"
    _review(
        db, user, "version_types", "edit", track_id=track.id, details={"types": list(dict.fromkeys(slugs))}
    )
    _touch(db, track.id)
    db.flush()
    if watch and not was_missing:
        _announce_original_missing(db, track)
    return list(dict.fromkeys(slugs))


@revisions_metadata.recorded(
    ("credits",), action="credits", summary="Credits changed", tracks=lambda a: [a["track"].id]
)
def set_credits(db: Session, user: User, track: Track, credits: list[dict[str, Any]]) -> None:
    """Replace the credits of a recording; automatic credits stop until the lock is removed."""
    seen: set[tuple[str, str]] = set()
    clean: list[tuple[str, str, uuid.UUID | None]] = []
    for n, item in enumerate(credits):
        name, role = str(item.get("name") or "").strip(), str(item.get("role") or "")
        if not name or len(name) > 500:
            raise ValidationFailed({f"credits.{n}.name": ["enter a name"]})
        if role not in CREDIT_ROLES:
            raise ValidationFailed({f"credits.{n}.role": [f"one of {', '.join(CREDIT_ROLES)}"]})
        artist_id = item.get("artist_id")
        if artist_id is not None and db.get(Artist, artist_id) is None:
            raise ValidationFailed({f"credits.{n}.artist_id": ["no such artist"]})
        if (role, name.lower()) not in seen:
            seen.add((role, name.lower()))
            clean.append((name, role, artist_id))
    db.execute(delete(RecordingArtistCredit).where(RecordingArtistCredit.track_id == track.id))
    db.flush()
    for position, (name, role, artist_id) in enumerate(clean):
        db.add(RecordingArtistCredit(track_id=track.id, name=name, role=role, position=position, origin="user",
                                     verified=True, confidence=1.0, artist_id=artist_id or _artist_id(db, name)))  # fmt: skip
    if db.get(MetadataLock, ("track", track.id, "credits")) is None:
        db.add(MetadataLock(entity_type="track", entity_id=track.id, field="credits", locked_by_id=user.id))
    _review(db, user, "credits", "edit", track_id=track.id, details={"count": len(clean)})
    db.flush()


def unlock_credits(db: Session, track: Track) -> None:
    db.execute(delete(MetadataLock).where(MetadataLock.entity_type == "track", MetadataLock.entity_id == track.id,
                                          MetadataLock.field == "credits"))  # fmt: skip
    track.versions_checked_at = None
    db.flush()


def credits(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[RecordingArtistCredit]]:
    out: dict[uuid.UUID, list[RecordingArtistCredit]] = defaultdict(list)
    if track_ids:
        for credit in db.scalars(select(RecordingArtistCredit).where(RecordingArtistCredit.track_id.in_(track_ids))
                                 .order_by(RecordingArtistCredit.role, RecordingArtistCredit.position)):  # fmt: skip
            out[credit.track_id].append(credit)
    return out


def get_relationship(db: Session, relationship_id: uuid.UUID) -> RecordingRelationship:
    row = db.get(RecordingRelationship, relationship_id)
    if row is None:
        raise NotFound("Relationship not found.")
    return row


@revisions_metadata.recorded(_LINK_FIELDS, action="relationships", summary="Recording linked",
                             tracks=lambda a: [a["track"].id])  # fmt: skip
def add_relationship(db: Session, user: User, track: Track, *, kind: str, composition_id: uuid.UUID | None = None,
                     related_track_id: uuid.UUID | None = None, new_composition: dict[str, Any] | None = None) -> RecordingRelationship:  # fmt: skip
    """Link a recording by hand (confirmed). Mashups and medleys may perform several compositions."""
    if kind == "recording_of":
        if new_composition is not None:
            composition = create_composition(db, user, **new_composition)
            composition_id = composition.id
        if composition_id is None or db.get(Composition, composition_id) is None:
            raise ValidationFailed({"composition_id": ["choose a composition"]})
    elif kind == "derived_from":
        if related_track_id is None or db.get(Track, related_track_id) is None:
            raise ValidationFailed({"related_track_id": ["choose a recording"]})
        if creates_cycle(db, track.id, related_track_id):
            raise ValidationFailed({"related_track_id": ["that recording is already derived from this one"]})
    else:
        raise ValidationFailed({"kind": ["recording_of or derived_from"]})
    query = select(RecordingRelationship).where(
        RecordingRelationship.track_id == track.id, RecordingRelationship.kind == kind
    )
    query = (query.where(RecordingRelationship.composition_id == composition_id) if kind == "recording_of"
             else query.where(RecordingRelationship.related_track_id == related_track_id))  # fmt: skip
    row = db.scalar(query)
    created = row is None
    if row is None:
        row = RecordingRelationship(track_id=track.id, kind=kind, composition_id=composition_id,
                                    related_track_id=related_track_id)  # fmt: skip
        db.add(row)
    row.status, row.origin, row.method, row.confidence = "confirmed", "user", "manual", 1.0
    row.reviewed_by_id, row.reviewed_at = user.id, utcnow()
    db.flush()
    if created:
        _announce_relationship(db, row)
    version_events.established(db, row, "linked")
    _review(db, user, "relationship", "create", track_id=track.id, relationship_id=row.id,
            composition_id=composition_id, details={"kind": kind, "related_track_id": str(related_track_id) if related_track_id else None})  # fmt: skip
    _touch(db, track.id, related_track_id)
    return row


@revisions_metadata.recorded(_LINK_FIELDS, action="relationships", summary="Recording link reviewed",
                             tracks=lambda a: [a["row"].track_id])  # fmt: skip
def review_relationship(
    db: Session, user: User, row: RecordingRelationship, status: str
) -> RecordingRelationship:
    if status not in ("confirmed", "rejected"):
        raise ValidationFailed({"status": ["confirmed or rejected"]})
    was_confirmed = row.status == "confirmed"
    if status == "confirmed" and row.kind == "derived_from" and row.related_track_id is not None:
        # Confirming re-checks the chain (other links may have been confirmed since).
        row.status = "rejected"
        db.flush()
        if creates_cycle(db, row.track_id, row.related_track_id):
            raise ValidationFailed({"status": ["confirming this would make a derivation loop"]})
    row.status, row.reviewed_by_id, row.reviewed_at = status, user.id, utcnow()
    db.flush()
    _review(db, user, "relationship", "confirm" if status == "confirmed" else "reject", track_id=row.track_id,
            relationship_id=row.id, composition_id=row.composition_id)  # fmt: skip
    if status == "confirmed" and not was_confirmed:
        version_events.established(db, row, "confirmed")
    if status == "confirmed" and row.kind == "derived_from" and row.related_track_id is not None:
        track, original = db.get(Track, row.track_id), db.get(Track, row.related_track_id)
        if track is not None and original is not None:
            kinds = set(active_types(db, [track.id]).get(track.id, []))
            _performance_credits(db, track, original, types_map(db), kinds)
            _suggest_original_genres(db, track, original, types_map(db), kinds)
    _touch(db, row.track_id, row.related_track_id)
    return row


@revisions_metadata.recorded(_LINK_FIELDS, action="relationships", summary="Recording link removed",
                             tracks=lambda a: [a["row"].track_id])  # fmt: skip
def delete_relationship(db: Session, user: User, row: RecordingRelationship, *, forget: bool = False) -> None:
    """Hand-made links are deleted; automatic ones are rejected so detection doesn't suggest them again, unless
    ``forget`` is set: then the automatic link is deleted too and a later detection pass may suggest it again."""
    if row.origin == "user" or forget:
        _review(db, user, "relationship", "delete", track_id=row.track_id, composition_id=row.composition_id,
                details={"kind": row.kind, "origin": row.origin})  # fmt: skip
        track_ids = (row.track_id, row.related_track_id)
        db.delete(row)
        db.flush()
        _touch(db, *track_ids)
    else:
        review_relationship(db, user, row, "rejected")
    db.flush()


def prune_compositions(db: Session) -> int:
    """Remove automatic songs that are left with at most one recording (the rest were rejected or deleted).

    Songs that were made or verified by hand, or that carry a MusicBrainz work id, are always kept, as are songs
    with a hand-made link or a link someone confirmed.
    """
    live = (
        select(func.count())
        .where(
            RecordingRelationship.composition_id == Composition.id,
            RecordingRelationship.kind == "recording_of",
            RecordingRelationship.status != "rejected",
        )
        .correlate(Composition)
        .scalar_subquery()
    )
    by_hand = (
        select(RecordingRelationship.id)
        .where(
            RecordingRelationship.composition_id == Composition.id,
            or_(
                RecordingRelationship.origin == "user",
                (RecordingRelationship.status == "confirmed")
                & or_(
                    RecordingRelationship.reviewed_at.isnot(None),
                    RecordingRelationship.reviewed_by_id.isnot(None),
                ),
            ),
        )
        .correlate(Composition)
        .exists()
    )
    ids = list(db.scalars(select(Composition.id).where(
        Composition.origin == "auto", Composition.verified.is_(False), Composition.musicbrainz_work_id.is_(None),
        live <= 1, ~by_hand)))  # fmt: skip
    if not ids:
        return 0
    members = list(db.scalars(select(RecordingRelationship.track_id).where(
        RecordingRelationship.composition_id.in_(ids))))  # fmt: skip
    db.execute(delete(Composition).where(Composition.id.in_(ids)))
    _touch(db, *members)
    db.flush()
    return len(ids)


def review_queue(db: Session, *, limit: int, offset: int) -> tuple[list[RecordingRelationship], int]:
    base = select(RecordingRelationship).where(RecordingRelationship.status == "suggested")
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = list(db.scalars(base.order_by(RecordingRelationship.confidence.desc(), RecordingRelationship.created_at)
                           .limit(limit).offset(offset)))  # fmt: skip
    return rows, int(total)


def suggested_types(db: Session, *, limit: int) -> list[RecordingVersionAssignment]:
    return list(db.scalars(select(RecordingVersionAssignment).where(RecordingVersionAssignment.status == "suggested")
                           .order_by(RecordingVersionAssignment.confidence.desc()).limit(limit)))  # fmt: skip


@revisions_metadata.recorded(("version_types",), action="version_types", summary="Version type reviewed",
                             tracks=lambda a: [a["track_id"]])  # fmt: skip
def review_type(db: Session, user: User, track_id: uuid.UUID, slug: str, status: str) -> None:
    row = db.get(RecordingVersionAssignment, (track_id, slug))
    if row is None:
        raise NotFound("Version type not found on this track.")
    if status not in ("confirmed", "rejected"):
        raise ValidationFailed({"status": ["confirmed or rejected"]})
    row.status, row.origin = status, "user"
    _review(db, user, "version_types", "confirm" if status == "confirmed" else "reject", track_id=track_id,
            details={"type": slug})  # fmt: skip
    _touch(db, track_id)
    db.flush()


# --- compositions ---------------------------------------------------------------------------------------------


def get_composition(db: Session, composition_id: uuid.UUID) -> Composition:
    row = db.get(Composition, composition_id)
    if row is None:
        raise NotFound("Composition not found.")
    return row


def create_composition(db: Session, user: User | None, *, title: str, original_artist: str | None = None,
                       musicbrainz_work_id: uuid.UUID | None = None, genre_ids: list[uuid.UUID] | None = None,
                       original_track_id: uuid.UUID | None = None) -> Composition:  # fmt: skip
    title = (title or "").strip()
    if not title or len(title) > 500:
        raise ValidationFailed({"title": ["enter a title"]})
    if musicbrainz_work_id is not None and db.scalar(select(Composition.id).where(
            Composition.musicbrainz_work_id == musicbrainz_work_id)) is not None:  # fmt: skip
        raise ValidationFailed({"musicbrainz_work_id": ["another composition has this work id"]})
    if original_track_id is not None and db.get(Track, original_track_id) is None:
        raise ValidationFailed({"original_track_id": ["no such recording"]})
    row = Composition(title=title, title_normalized=detect.title_key(title), origin="user", verified=True,
                      musicbrainz_work_id=musicbrainz_work_id, original_artist_name=(original_artist or None),
                      original_track_id=original_track_id)  # fmt: skip
    db.add(row)
    db.flush()
    if original_artist:
        _composition_artist(db, row, original_artist, "original_artist")
    if genre_ids:
        set_composition_genres(db, row, genre_ids)
    _review(db, user, "composition", "create", composition_id=row.id, details={"title": title})
    return row


def update_composition(db: Session, user: User, row: Composition, fields: dict[str, Any]) -> Composition:
    if fields.get("title"):
        row.title = str(fields["title"]).strip()[:500]
        row.title_normalized = detect.title_key(row.title)
    if "musicbrainz_work_id" in fields:
        work = fields["musicbrainz_work_id"]
        if work is not None and db.scalar(select(Composition.id).where(Composition.musicbrainz_work_id == work,
                                                                        Composition.id != row.id)) is not None:  # fmt: skip
            raise ValidationFailed({"musicbrainz_work_id": ["another composition has this work id"]})
        row.musicbrainz_work_id = work
    if "original_track_id" in fields:
        track_id = fields["original_track_id"]
        if track_id is not None and db.get(Track, track_id) is None:
            raise ValidationFailed({"original_track_id": ["no such recording"]})
        row.original_track_id = track_id
    for key in ("iswc", "language", "notes"):
        if key in fields:
            setattr(row, key, fields[key] or None)
    if "original_artist" in fields:
        row.original_artist_name = fields["original_artist"] or None
        db.execute(delete(CompositionArtist).where(CompositionArtist.composition_id == row.id,
                                                   CompositionArtist.role == "original_artist"))  # fmt: skip
        if row.original_artist_name:
            _composition_artist(db, row, row.original_artist_name, "original_artist")
    if "artists" in fields and fields["artists"] is not None:
        db.execute(delete(CompositionArtist).where(CompositionArtist.composition_id == row.id,
                                                   CompositionArtist.role != "original_artist"))  # fmt: skip
        for n, item in enumerate(fields["artists"]):
            if item.get("role") not in COMPOSITION_ROLES or item.get("role") == "original_artist":
                raise ValidationFailed({f"artists.{n}.role": ["composer, songwriter, lyricist or arranger"]})
            _composition_artist(db, row, str(item.get("name") or "").strip(), item["role"], n)
    row.verified, row.origin = True, "user" if row.origin == "auto" else row.origin
    _review(db, user, "composition", "edit", composition_id=row.id, details={"fields": sorted(fields)})
    db.flush()
    return row


def set_composition_genres(db: Session, row: Composition, genre_ids: list[uuid.UUID]) -> None:
    for genre_id in genre_ids:
        if db.get(Genre, genre_id) is None:
            raise ValidationFailed({"genre_ids": ["no such genre"]})
    db.execute(delete(CompositionGenre).where(CompositionGenre.composition_id == row.id))
    for genre_id in dict.fromkeys(genre_ids):
        db.add(CompositionGenre(composition_id=row.id, genre_id=genre_id, source="user", confidence=1.0))
    db.flush()


def delete_composition(db: Session, user: User, row: Composition) -> None:
    """Delete a composition; its recordings stay and only lose the link."""
    members = list(
        db.scalars(
            select(RecordingRelationship.track_id).where(RecordingRelationship.composition_id == row.id)
        )
    )
    _review(db, user, "composition", "delete", details={"title": row.title, "recordings": len(members)})
    db.delete(row)
    _touch(db, *members)
    db.flush()


def merge_compositions(db: Session, user: User, source: Composition, target: Composition) -> Composition:
    if source.id == target.id:
        raise ValidationFailed({"into": ["choose another composition"]})
    for rel in db.scalars(
        select(RecordingRelationship).where(RecordingRelationship.composition_id == source.id)
    ):
        clash = db.scalar(select(RecordingRelationship).where(RecordingRelationship.track_id == rel.track_id,
                                                              RecordingRelationship.composition_id == target.id))  # fmt: skip
        if clash is None:
            rel.composition_id = target.id
        else:
            if rel.status == "confirmed" and clash.status != "confirmed":
                clash.status, clash.reviewed_by_id, clash.reviewed_at = "confirmed", user.id, utcnow()
            db.delete(rel)
    db.flush()
    for genre in db.scalars(select(CompositionGenre).where(CompositionGenre.composition_id == source.id)):
        if db.get(CompositionGenre, (target.id, genre.genre_id)) is None:
            db.add(CompositionGenre(composition_id=target.id, genre_id=genre.genre_id, source=genre.source,
                                    confidence=genre.confidence))  # fmt: skip
    for artist in db.scalars(select(CompositionArtist).where(CompositionArtist.composition_id == source.id)):
        _composition_artist(db, target, artist.name, artist.role, artist.position)
    target.original_track_id = target.original_track_id or source.original_track_id
    target.original_artist_name = target.original_artist_name or source.original_artist_name
    work = source.musicbrainz_work_id
    _review(
        db,
        user,
        "composition",
        "merge",
        composition_id=target.id,
        details={"from": str(source.id), "title": source.title},
    )
    from sonara.services.collections import merges as collection_merges

    collection_merges.on_composition_merge(db, source.id, target.id)  # Phase 37: Watch's composition targets
    from sonara.services.blend import merges as blend_merges

    blend_merges.on_composition_merge(db, source.id, target.id)  # Phase 42: songs that stay out of Blends
    from sonara.services.insights import merges as insights_merges

    insights_merges.merged(db, "work", source.id, target.id)  # Phase 43: saved filters, dashboards, reports
    from sonara.services.visualizer import merges as visualizer_merges

    visualizer_merges.merged(db, "work", source.id, target.id)  # Phase 44: rules and timelines
    db.delete(source)
    db.flush()
    if work is not None and target.musicbrainz_work_id is None:
        target.musicbrainz_work_id = work
        db.flush()
    return target


def composition_members(
    db: Session, composition_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[RecordingRelationship]]:
    out: dict[uuid.UUID, list[RecordingRelationship]] = defaultdict(list)
    if composition_ids:
        for rel in db.scalars(select(RecordingRelationship).where(
                RecordingRelationship.composition_id.in_(composition_ids), RecordingRelationship.status != "rejected")
                .order_by(RecordingRelationship.created_at)):  # fmt: skip
            if rel.composition_id is not None:
                out[rel.composition_id].append(rel)
    return out


def composition_artists(db: Session, composition_id: uuid.UUID) -> list[CompositionArtist]:
    return list(db.scalars(select(CompositionArtist).where(CompositionArtist.composition_id == composition_id)
                           .order_by(CompositionArtist.role, CompositionArtist.position)))  # fmt: skip


def composition_genres(db: Session, composition_id: uuid.UUID) -> list[tuple[Genre, CompositionGenre]]:
    rows = db.execute(select(Genre, CompositionGenre).join(CompositionGenre, CompositionGenre.genre_id == Genre.id)
                      .where(CompositionGenre.composition_id == composition_id)
                      .order_by(CompositionGenre.confidence.desc(), Genre.name))  # fmt: skip
    return [(genre, link) for genre, link in rows]


def search_compositions(
    db: Session, query: str | None, *, limit: int, offset: int, genre_id: uuid.UUID | None = None
) -> tuple[list[Composition], int]:
    base = select(Composition)
    if genre_id is not None:
        from sonara.services.metadata.genres import GenreIndex

        if db.get(Genre, genre_id) is None:
            raise NotFound("Genre not found.")
        ids = {genre_id} | GenreIndex.load(db).descendants(genre_id)
        base = base.where(select(CompositionGenre.composition_id).where(
            CompositionGenre.composition_id == Composition.id, CompositionGenre.genre_id.in_(ids)).exists())  # fmt: skip
    if query:
        key = detect.title_key(query)
        base = base.where(or_(Composition.title_normalized.contains(key), func.lower(Composition.original_artist_name)
                              .contains(query.lower())))  # fmt: skip
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = list(
        db.scalars(base.order_by(Composition.title_normalized, Composition.id).limit(limit).offset(offset))
    )
    return rows, int(total)


# --- similarity evidence (Phase 33) -----------------------------------------------------------------------------------


def similarities(
    db: Session, pairs: list[tuple[uuid.UUID, uuid.UUID]]
) -> dict[frozenset[uuid.UUID], list[RecordingSimilarityScore]]:
    """What was measured between pairs of recordings (fingerprint, tempo, adjusted audio), keyed by the pair. Failed
    comparisons are left out."""
    wanted = {frozenset(p) for p in pairs if p[0] != p[1]}
    if not wanted:
        return {}
    ids = {i for p in wanted for i in p}
    out: dict[frozenset[uuid.UUID], list[RecordingSimilarityScore]] = defaultdict(list)
    rows = db.scalars(select(RecordingSimilarityScore).where(RecordingSimilarityScore.track_a_id.in_(ids),
                                                             RecordingSimilarityScore.track_b_id.in_(ids))
                      .order_by(RecordingSimilarityScore.method))  # fmt: skip
    for row in rows:
        key = frozenset((row.track_a_id, row.track_b_id))
        if key in wanted and not (row.details or {}).get("error"):
            out[key].append(row)
    return dict(out)
