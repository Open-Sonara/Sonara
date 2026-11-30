"""Lyrics a track could use, and making one of them the song's lyrics (Phase 32a).

People with ``metadata.edit`` see every lyrics a track could have: what's stored now, the file's tags and sidecar
``.lrc``, and LRCLIB's records (the exact signature match and the search results, not just the one an automatic
lookup would pick). Listing saves nothing. They preview one against the song, fix its timing, and confirm it
(``choose``): the lyrics are kept, locked like a hand edit so lookups and rescans leave them alone, with where they
came from recorded so the existing rules keep working. Lyrics from LRCLIB keep LRCLIB as their source (they're
never shared back to it, and can be reported there) unless the person retimed them by hand, which makes them a
hand edit. LRCLIB's answers are cached per track for a few minutes, so previewing and confirming don't ask again.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, replace
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ServiceUnavailable, ValidationFailed
from sonara.core.redis import get_redis
from sonara.models import Track, TrackLyrics
from sonara.providers.metadata import lrclib
from sonara.services import matching
from sonara.services.library import lyrics

logger = logging.getLogger(__name__)

CACHE_TTL_S = 600
MATCH_DELTA_MS = 3000  # "matches the song's length": LRCLIB's record is within 3 s of the track
LOCAL = ("embedded", "sidecar")
_CACHE = "lyrics:candidates:{}"


@dataclass(frozen=True, slots=True)
class Candidate:
    id: str  # current | embedded | sidecar | lrclib:<id>
    source: str  # where the lyrics come from: lrclib | embedded | sidecar, or the stored source for current
    current: bool
    provider_id: str | None
    title: str | None  # as LRCLIB has them (null for the file's own lyrics)
    artist: str | None
    album: str | None
    duration_ms: int | None
    duration_match: bool | None  # null when either length is unknown, or for the file's own lyrics
    signature: bool  # LRCLIB's exact match for the track's title, artist, album and length
    instrumental: bool
    lrc: str | None
    plain: str | None
    offset_ms: int = 0  # the stored timing correction (current only)
    locked: bool = False  # current only: a hand edit or an earlier choice

    @property
    def kind(self) -> str:
        if self.instrumental:
            return "instrumental"
        if lyrics.has_words(self.lrc):
            return "word_synced"
        return "synced" if self.lrc else "plain"

    def content(self) -> tuple[str | None, str | None, bool]:
        return self.lrc, self.plain, self.instrumental


@dataclass(frozen=True, slots=True)
class Candidates:
    items: list[Candidate]
    lrclib: str  # ok | disabled | not_searched (no title or artist) | unavailable | error
    lrclib_error: str | None = None


# --- LRCLIB ------------------------------------------------------------------------------------------------------


def _from_cache(track: Track) -> list[tuple[lrclib.Record, bool]] | None:
    try:
        raw = get_redis().get(_CACHE.format(track.id))
    except Exception:  # the cache is a convenience: without Redis, LRCLIB is asked again
        return None
    if not isinstance(raw, str):
        return None
    try:
        return [(lrclib.Record(**item["record"]), bool(item["signature"])) for item in json.loads(raw)]
    except (ValueError, TypeError, KeyError):
        return None


def _to_cache(track: Track, records: list[tuple[lrclib.Record, bool]]) -> None:
    data = json.dumps([{"record": asdict(record), "signature": signature} for record, signature in records])
    try:
        get_redis().set(_CACHE.format(track.id), data, ex=CACHE_TTL_S)
    except Exception:
        logger.info("could not cache lyrics candidates", extra={"track_id": str(track.id)})


def _ask_lrclib(ref: matching.TrackRef) -> list[tuple[lrclib.Record, bool]]:
    """The exact signature match (when there is one) and the search results, each record once."""
    artist = ref.artists[0]
    duration_s = round(ref.duration_ms / 1000) if ref.duration_ms else None
    exact = lrclib.get(ref.title, artist, ref.album, duration_s)
    records: list[tuple[lrclib.Record, bool]] = [(exact, True)] if exact is not None else []
    seen = {record.id for record, _ in records}
    for record in lrclib.search(matching.bare_title(ref.title), artist):
        if record.id not in seen:
            seen.add(record.id)
            records.append((record, False))
    return records


def _duration_match(track: Track, duration_ms: int | None) -> bool | None:
    if not track.duration_ms or not duration_ms:
        return None
    return abs(track.duration_ms - duration_ms) <= MATCH_DELTA_MS


def _lrclib_candidate(track: Track, record: lrclib.Record, signature: bool) -> Candidate | None:
    found = lyrics._from_record(record)
    if found is None and not record.instrumental:
        return None  # an empty record
    duration = round(record.duration_s * 1000) if record.duration_s else None
    return Candidate(
        id=f"lrclib:{record.id}", source="lrclib", current=False, provider_id=record.id,
        title=record.title or None, artist=record.artist or None, album=record.album, duration_ms=duration,
        duration_match=_duration_match(track, duration), signature=signature,
        instrumental=found is None and record.instrumental,
        lrc=found.synced if found else None, plain=found.plain if found else None,
    )  # fmt: skip


def _order(ref: matching.TrackRef, candidates: list[tuple[Candidate, lrclib.Record]]) -> list[Candidate]:
    """Best first: the signature match, then lengths that match, the matching engine's score, word timings."""

    def key(item: tuple[Candidate, lrclib.Record]) -> tuple[int, int, int, int]:
        candidate, record = item
        score = matching.score(ref, lyrics._candidate(record)).score
        level = {"word_synced": 3, "synced": 2, "plain": 1}.get(candidate.kind, 0)
        return (int(candidate.signature), int(candidate.duration_match is True), score, level)

    return [candidate for candidate, _ in sorted(candidates, key=key, reverse=True)]  # stable: LRCLIB's order


def _lrclib_candidates(db: Session, track: Track, refresh: bool) -> tuple[list[Candidate], str, str | None]:
    from sonara.services.metadata.enrichment import track_ref

    if not lyrics.settings(db).lrclib_enabled:
        return [], "disabled", None
    ref = track_ref(db, track)
    if not ref.artists or not ref.title.strip():
        return [], "not_searched", None
    records = None if refresh else _from_cache(track)
    if records is None:
        try:
            records = _ask_lrclib(ref)
        except lrclib.Unavailable as exc:
            return [], "unavailable", str(exc)
        except lrclib.LrclibError as exc:
            return [], "error", str(exc)
        _to_cache(track, records)
    built = [
        (c, record) for record, signature in records if (c := _lrclib_candidate(track, record, signature))
    ]
    return _order(ref, built), "ok", None


# --- the file and what's stored ----------------------------------------------------------------------------------


def _local(source: str, found: lyrics.Found | None) -> Candidate | None:
    if found is None:
        return None
    return Candidate(id=source, source=source, current=False, provider_id=None, title=None, artist=None, album=None,
                     duration_ms=None, duration_match=None, signature=False, instrumental=False, lrc=found.synced,
                     plain=found.plain)  # fmt: skip


def _local_candidates(db: Session, track: Track) -> list[Candidate]:
    read = lyrics.read_file(db, track)
    if read is None:
        return []
    embedded, sidecar = lyrics.local_lyrics(*read)
    return [c for c in (_local("embedded", embedded), _local("sidecar", sidecar)) if c is not None]


def _current(row: TrackLyrics | None) -> Candidate | None:
    if row is None or row.status not in ("found", "instrumental"):
        return None
    if row.status == "found" and not (row.synced_lrc or row.plain_text):
        return None
    return Candidate(
        id="current", source=row.source or "user", current=True, provider_id=row.provider_id, title=None,
        artist=None, album=None, duration_ms=None, duration_match=None, signature=False,
        instrumental=row.status == "instrumental", lrc=row.synced_lrc, plain=row.plain_text,
        offset_ms=row.offset_ms if row.synced_lrc else 0, locked=row.locked,
    )  # fmt: skip


def list_for(db: Session, track: Track, *, refresh: bool = False) -> Candidates:
    """Every lyrics this track could use, best first after what's stored now. Nothing is saved."""
    current = _current(db.get(TrackLyrics, track.id))
    found, state, error = _lrclib_candidates(db, track, refresh)
    items: list[Candidate] = []
    seen: dict[tuple[str | None, str | None, bool], int] = {}
    for candidate in [*([current] if current else []), *_local_candidates(db, track), *found]:
        key = candidate.content()
        if key in seen:
            # The same lyrics twice (what's stored came from the file or from this record): listed once, with the
            # record's details on the first.
            first = items[seen[key]]
            if first.title is None and candidate.title is not None:
                items[seen[key]] = replace(first, title=candidate.title, artist=candidate.artist,
                                           album=candidate.album, duration_ms=candidate.duration_ms,
                                           duration_match=candidate.duration_match)  # fmt: skip
            continue
        seen[key] = len(items)
        items.append(candidate)
    return Candidates(items=items, lrclib=state, lrclib_error=error)


def resolve(db: Session, track: Track, candidate_id: str) -> Candidate:
    """One candidate by its id, from the cache when LRCLIB was asked recently (LRCLIB is asked by id otherwise)."""
    if candidate_id == "current":
        current = _current(db.get(TrackLyrics, track.id))
        if current is None:
            raise NotFound("This track has no lyrics stored.")
        return current
    if candidate_id in LOCAL:
        found = next((c for c in _local_candidates(db, track) if c.id == candidate_id), None)
        if found is None:
            raise NotFound("The file doesn't have these lyrics any more.")
        return found
    kind, _, provider_id = candidate_id.partition(":")
    if kind != "lrclib" or not provider_id.isdigit():
        raise ValidationFailed({"candidate": ["unknown lyrics; list them again"]})
    for cached, signature in _from_cache(track) or []:
        if cached.id == provider_id and (candidate := _lrclib_candidate(track, cached, signature)):
            return candidate
    if not lyrics.settings(db).lrclib_enabled:
        raise ServiceUnavailable("Lyrics lookups are turned off on this server.")
    try:
        record = lrclib.get_by_id(provider_id)
    except lrclib.LrclibError as exc:
        raise ServiceUnavailable(f"Couldn't reach LRCLIB: {exc}") from exc
    candidate = _lrclib_candidate(track, record, False) if record is not None else None
    if candidate is None:
        raise NotFound("LRCLIB doesn't have these lyrics any more.")
    return candidate


# --- choosing ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Choice:
    row: TrackLyrics
    candidate: Candidate
    retimed: bool  # the person changed the text or its timings: kept as a hand edit


def _unchanged(candidate: Candidate, lrc: str | None, plain: str | None, instrumental: bool) -> bool:
    if instrumental or candidate.instrumental:
        return instrumental and candidate.instrumental
    if lrc is not None:
        return candidate.lrc is not None and lyrics.parse_lrc(lrc) == lyrics.parse_lrc(candidate.lrc)
    return candidate.lrc is None and plain == candidate.plain


def choose(db: Session, track: Track, *, candidate_id: str, lrc: str | None, plain: str | None, instrumental: bool,
           offset_ms: int, language: str | None) -> Choice:  # fmt: skip
    """Make a candidate the track's lyrics, possibly retimed by the person, with a timing offset.

    Without ``lrc``, ``plain`` or ``instrumental`` the candidate is kept as it is. With them, the text sent is kept;
    when it differs from the candidate (other words or other timings) it's a hand edit (source ``user``).
    """
    candidate = resolve(db, track, candidate_id)
    if lrc is None and plain is None and not instrumental:
        lrc, plain, instrumental = candidate.lrc, candidate.plain, candidate.instrumental
    lrc, plain = lyrics.checked_text(lrc, plain, instrumental)
    unchanged = _unchanged(candidate, lrc, plain, instrumental)
    if unchanged and lrc is not None and plain is None:
        plain = candidate.plain
    stored = db.get(TrackLyrics, track.id)
    keep_language = language if language is not None else (stored.language if stored is not None else None)
    row = lyrics.store_locked(
        db, track, lrc=lrc, plain=plain, instrumental=instrumental,
        source=candidate.source if unchanged else "user", provider_id=candidate.provider_id if unchanged else None,
        language=(keep_language or "").strip()[:16] or None, offset_ms=offset_ms,
    )  # fmt: skip
    return Choice(row=row, candidate=candidate, retimed=not unchanged)


def describe(candidate: Candidate) -> dict[str, Any]:
    return {"candidate": candidate.id, "source": candidate.source, "kind": candidate.kind}
