"""Track matching engine: find the local recording that corresponds to an external track reference.

Scoring (0-100) is explainable: every factor is returned so the UI can show *why* a match was
proposed. Version markers (live, remix, sped up, karaoke, …) are compared explicitly so a studio
recording never silently matches a live or sped-up one.

Decisions use configurable thresholds (defaults: auto >= 95, review >= 80, otherwise manual). The
labeled fixtures in ``tests/unit/test_matching.py`` are the calibration set: change weights only
together with those tests.
"""

from __future__ import annotations

import contextlib
import re
import uuid
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from sonara.models import Track
from sonara.services.library.text import featured_from_title, fold, search_key, version_tags

# Version markers whose mismatch means "a different recording". Remasters and radio edits are the
# same performance, so they only reduce confidence below the auto-link threshold.
_HARD_VERSIONS = frozenset(
    {"live", "remix", "acoustic", "instrumental", "karaoke", "demo", "sped_up", "slowed", "cover", "extended"}
)
_SOFT_VERSIONS = frozenset({"remaster", "radio_edit"})
_DECORATION = re.compile(r"\s*([\(\[\{][^\)\]\}]*[\)\]\}])|\s+-\s+.*$")

WEIGHTS = {"title": 0.45, "artist": 0.30, "duration": 0.15, "album": 0.10}


@dataclass(frozen=True, slots=True)
class Thresholds:
    auto: int = 95
    review: int = 80


@dataclass(frozen=True, slots=True)
class TrackRef:
    """Normalized description of a track to match (from an import, a subscription, or a file)."""

    title: str
    artists: tuple[str, ...] = ()
    album: str | None = None
    duration_ms: int | None = None
    isrc: str | None = None
    musicbrainz_recording_id: str | None = None
    explicit: bool | None = None


@dataclass(slots=True)
class Candidate:
    title: str
    artists: list[str]
    album: str | None
    duration_ms: int | None
    isrc: str | None = None
    musicbrainz_recording_id: str | None = None
    explicit: bool | None = None
    version_tags: list[str] = field(default_factory=list)
    track_id: uuid.UUID | None = None


@dataclass(slots=True)
class MatchScore:
    score: int
    factors: dict[str, object]


@dataclass(slots=True)
class MatchResult:
    decision: str  # auto | review | manual
    best: tuple[uuid.UUID, MatchScore] | None
    candidates: list[tuple[uuid.UUID, MatchScore]]


def bare_title(title: str) -> str:
    """'Get Lucky (feat. Pharrell) [Radio Edit]' -> 'Get Lucky' (original spelling kept)."""
    return _DECORATION.sub("", title or "").strip() or (title or "")


def core_title(title: str) -> str:
    """'Get Lucky (feat. Pharrell) [Radio Edit]' -> 'get lucky'."""
    return search_key(bare_title(title))


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ratio = SequenceMatcher(None, a, b).ratio()
    tokens_a, tokens_b = set(a.split()), set(b.split())
    shared = tokens_a & tokens_b
    jaccard = len(shared) / len(tokens_a | tokens_b) if tokens_a | tokens_b else 0.0
    if not shared:
        # No word in common ("hello" vs "hell"): character similarity alone is weak evidence.
        ratio *= 0.7
    return max(ratio, jaccard)


_COLLAB_SPLIT = re.compile(r"\s*(?:,|&|\+|\band\b|\bx\b|\bwith\b|\bvs\.?)\s*", re.IGNORECASE)


def _expand(names: list[str]) -> list[str]:
    """For comparison only: also consider the parts of collaboration strings ("A & B" -> A, B)."""
    expanded: list[str] = []
    for name in names:
        expanded.append(name)
        parts = [p for p in _COLLAB_SPLIT.split(name) if p]
        if len(parts) > 1:
            expanded.extend(parts)
    return list(dict.fromkeys(expanded))


def _artist_score(source: tuple[str, ...], candidate: list[str]) -> float:
    src = [fold(a) for a in source if a]
    cand = _expand([fold(a) for a in candidate if a])
    if src and cand and not any(n in cand for n in src):
        parts = _expand(src)
        if len(parts) > len(src):
            src = [p for p in parts if p not in src]
    if not src or not cand:
        return 0.5  # unknown: neither confirm nor reject
    matched = 0
    for name in src:
        if any(name == c or _similarity(name, c) >= 0.9 for c in cand):
            matched += 1
    if matched == 0:
        # "A & B" written as one artist on one side and split on the other.
        joined_src, joined_cand = " ".join(src), " ".join(cand)
        return 0.8 if _similarity(joined_src, joined_cand) >= 0.85 else 0.0
    primary_ok = any(src[0] == c or _similarity(src[0], c) >= 0.9 for c in cand)
    return (0.7 if primary_ok else 0.5) + 0.3 * (matched / len(src))


def _duration_score(a: int | None, b: int | None) -> tuple[float, int | None]:
    if not a or not b:
        return 0.6, None
    delta = abs(a - b) / 1000
    if delta <= 2:
        return 1.0, round(delta)
    if delta <= 5:
        return 0.8, round(delta)
    if delta <= 10:
        return 0.4, round(delta)
    return 0.0, round(delta)


def score(ref: TrackRef, cand: Candidate) -> MatchScore:
    factors: dict[str, object] = {}
    ref_versions = set(version_tags(ref.title))
    cand_versions = set(cand.version_tags) | set(version_tags(cand.title))
    hard_diff = (ref_versions ^ cand_versions) & _HARD_VERSIONS
    soft_diff = (ref_versions ^ cand_versions) & _SOFT_VERSIONS

    isrc_match = bool(ref.isrc and cand.isrc and ref.isrc.upper() == cand.isrc.upper())
    mbid_match = bool(
        ref.musicbrainz_recording_id
        and cand.musicbrainz_recording_id
        and ref.musicbrainz_recording_id.lower() == cand.musicbrainz_recording_id.lower()
    )
    duration, delta_s = _duration_score(ref.duration_ms, cand.duration_ms)
    factors["duration_delta_s"] = delta_s

    if isrc_match or mbid_match:
        factors["identifier"] = "isrc" if isrc_match else "musicbrainz"
        value = 100.0 if duration >= 0.8 or delta_s is None else 88.0
    else:
        ref_feat = {fold(a) for a in featured_from_title(ref.title)}
        title = _similarity(core_title(ref.title), core_title(cand.title))
        artists = _artist_score(ref.artists + tuple(ref_feat), cand.artists)
        album = (
            _similarity(search_key(ref.album or ""), search_key(cand.album or ""))
            if ref.album and cand.album
            else 0.6
        )
        factors.update(title=round(title, 3), artist=round(artists, 3))
        # Weigh only the factors both sides actually provide: an unknown album or duration (e.g. a
        # typed "Artist - Title" list) must not count as a partial mismatch.
        parts = [("title", title), ("artist", artists)]
        if ref.duration_ms and cand.duration_ms:
            parts.append(("duration", duration))
            factors["duration"] = duration
        if ref.album and cand.album:
            parts.append(("album", album))
            factors["album"] = round(album, 3)
        value = 100 * sum(WEIGHTS[k] * v for k, v in parts) / sum(WEIGHTS[k] for k, _ in parts)
        if title < 0.6 or artists == 0.0:
            value = min(value, 60.0)
        elif title < 0.75:
            value = min(value, 70.0)  # e.g. "Hello" vs "Hell": too different to even suggest
        if title < 1.0:
            # Only an exact (normalized) title may auto-link without an identifier: "Hello" vs "Hell".
            factors["fuzzy_title"] = True
            value = min(value, 94.0)
        if delta_s is not None and delta_s > 30:
            value = min(value, 75.0)

    if hard_diff:
        factors["version_mismatch"] = sorted(hard_diff)
        value = min(value, 70.0)
    if soft_diff and not (isrc_match or mbid_match):
        # A shared ISRC/MBID already proves it is the same master; edition labels are cosmetic then.
        factors["edition_mismatch"] = sorted(soft_diff)
        value -= 10
    if ref.explicit is not None and cand.explicit is not None and ref.explicit != cand.explicit:
        factors["explicit_mismatch"] = True
        value -= 15
    return MatchScore(max(0, min(100, round(value))), factors)


def decide(best: int | None, thresholds: Thresholds) -> str:
    if best is None or best < thresholds.review:
        return "manual"
    return "auto" if best >= thresholds.auto else "review"


# --- database candidate search ------------------------------------------------------------------------------


def _candidate(track: Track) -> Candidate:
    return Candidate(
        title=track.title,
        artists=[a.name for a in track.display_artists],
        album=track.album.title if track.album else None,
        duration_ms=track.duration_ms,
        isrc=track.isrc,
        musicbrainz_recording_id=str(track.musicbrainz_recording_id)
        if track.musicbrainz_recording_id
        else None,
        explicit=track.explicit,
        version_tags=list(track.version_tags or []),
        track_id=track.id,
    )


def find_candidates(db: Session, ref: TrackRef, *, limit: int = 8, owned: bool = False) -> list[Track]:
    """Library tracks that could be ``ref``: available ones; with ``owned``, recordings in the recycle bin too (Phase
    40, VG22: an import matches what the library still owns instead of leaving a slot that could have it acquired
    again; the slot shows it unavailable until it's restored)."""
    conditions = []
    if ref.isrc:
        conditions.append(Track.isrc == ref.isrc.upper())
    if ref.musicbrainz_recording_id:
        with contextlib.suppress(ValueError):
            conditions.append(Track.musicbrainz_recording_id == uuid.UUID(ref.musicbrainz_recording_id))
    # search_text (title + artists + album) has a trigram GIN index; word similarity tolerates typos,
    # accents and extra words such as "(feat. …)".
    query = search_key(" ".join([core_title(ref.title), *(ref.artists[:1])]))
    if query:
        conditions.append(Track.search_text.op("%>")(query))
    if not conditions:
        return []
    similarity = func.word_similarity(query, Track.search_text) if query else func.random()
    usable = (
        or_(Track.available.is_(True), Track.deleted_at.is_not(None)) if owned else Track.available.is_(True)
    )
    stmt = (
        select(Track)
        .where(usable, or_(*conditions))
        .options(selectinload(Track.artist_links))
        .order_by(similarity.desc())
        .limit(limit)
    )
    return list(db.scalars(stmt).unique())


def match(db: Session, ref: TrackRef, thresholds: Thresholds, prefs: object | None = None, *,
          owned: bool = False) -> MatchResult:  # fmt: skip
    """Score the library for ``ref``. With a listener's version preferences (``prefs``), excluded versions never
    decide automatically, near-ties go to the preferred version, and (when asked) the preferred version of the
    matched song replaces it. ``owned``: recordings in the recycle bin are candidates too (:func:`find_candidates`)."""
    scored = [(t.id, score(ref, _candidate(t))) for t in find_candidates(db, ref, owned=owned)]
    scored.sort(key=lambda item: item[1].score, reverse=True)
    best = scored[0] if scored else None
    result = MatchResult(decide(best[1].score if best else None, thresholds), best, scored[:5])
    if prefs is not None:
        from sonara.services.versions.prefs import apply_to_match

        result = apply_to_match(db, result, ref.title, prefs, thresholds)  # type: ignore[arg-type]
    return result
