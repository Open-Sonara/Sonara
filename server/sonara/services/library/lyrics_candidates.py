"""Lyrics a track could use, and making one of them the song's lyrics (Phase 32a).

People with ``metadata.edit`` see every lyrics a track could have: what's stored now, the file's tags and sidecar
``.lrc``, and LRCLIB's records (the exact signature match and the search results, not just the one an automatic
lookup would pick). Listing saves nothing. They preview one against the song, fix its timing, and confirm it
(``choose``): the lyrics are kept, locked like a hand edit so lookups and rescans leave them alone, with where they
came from recorded so the existing rules keep working. Lyrics from LRCLIB keep LRCLIB as their source (they're
never shared back to it, and can be reported there) unless the person retimed them by hand, which makes them a
hand edit. LRCLIB's answers are cached per track for a few minutes, so previewing and confirming don't ask again.

Phase 33: lrc.red's lyrics are listed too when it's on (its best few catalog entries; they keep lrc.red as their
source even when retimed by hand, so lrc.red stays credited and they're never shared to LRCLIB). A speed edit also
gets its original's lyrics retimed to it: the original's own stored lyrics when it's in the library (``retimed``,
tempo ratio from both recordings' BPM, else their lengths) and the original's LRCLIB lyrics (``lrclib_original``, by
the lengths), each with the ratio, so a person can choose them when ``retimed_lyrics`` is ``suggest``. Covers and
other new performances never get another recording's timing. Groups follow the ``provider_order`` setting.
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
LRCRED_ENTRIES = 3  # lrc.red catalog entries asked for their lyrics (each is a request or two)
_CACHE = "lyrics:candidates:{}"
_LRCRED_CACHE = "lyrics:candidates:lrcred:{}"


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
    ratio: float | None = (
        None  # retimed: how much faster (above 1) or slower the edit plays than its original
    )
    ratio_basis: str | None = (
        None  # retimed: bpm (both recordings' measured tempo) | duration (their lengths)
    )
    original_track_id: str | None = None  # retimed from the original in the library
    link: str | None = None  # lrc.red: the song's page there (its terms ask for a link wherever it's shown)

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
    lrcred: str = "disabled"  # ok | disabled | not_searched | unavailable | error
    lrcred_error: str | None = None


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


# --- lrc.red -----------------------------------------------------------------------------------------------------


def _lrcred_candidate(track: Track, found: Any) -> Candidate | None:
    from sonara.providers.metadata import lrcred

    got = lyrics._found(lyrics.LRCRED, found.synced, found.plain, found.isrc)
    if got is None:
        return None
    duration = round(found.duration_s * 1000) if found.duration_s else None
    return Candidate(
        id=f"lrcred:{found.isrc}", source=lyrics.LRCRED, current=False, provider_id=found.isrc,
        title=found.title or None, artist=found.artist or None, album=found.album, duration_ms=duration,
        duration_match=_duration_match(track, duration), signature=False, instrumental=False, lrc=got.synced,
        plain=got.plain, link=lrcred.page_url(found.isrc),
    )  # fmt: skip


def _lrcred_cache(track: Track, items: list[Any] | None = None) -> list[Any] | None:
    from sonara.providers.metadata import lrcred

    key = _LRCRED_CACHE.format(track.id)
    try:
        if items is not None:
            get_redis().set(key, json.dumps([asdict(i) for i in items]), ex=CACHE_TTL_S)
            return items
        raw = get_redis().get(key)
        return [lrcred.Lyrics(**item) for item in json.loads(raw)] if isinstance(raw, str) else None
    except Exception:  # the cache is a convenience
        return None


def _lrcred_candidates(db: Session, track: Track, refresh: bool) -> tuple[list[Candidate], str, str | None]:
    from sonara.providers.metadata import lrcred
    from sonara.services.metadata.enrichment import track_ref

    contact = lyrics.lrcred_contact(lyrics.settings(db))
    if contact is None:
        return [], "disabled", None
    ref = track_ref(db, track)
    if not ref.artists or not ref.title.strip():
        return [], "not_searched", None
    found = None if refresh else _lrcred_cache(track)
    if found is None:
        try:
            hits = lrcred.search(matching.bare_title(ref.title), ref.artists[0], contact)
            ranked = sorted(hits, key=lambda h: -matching.score(ref, matching.Candidate(
                title=h.title, artists=[h.artist], album=h.album,
                duration_ms=round(h.duration_s * 1000) if h.duration_s else None)).score)  # fmt: skip
            found = [
                item for h in ranked[:LRCRED_ENTRIES] if (item := lrcred.lyrics(h.isrc, contact)) is not None
            ]
        except lrcred.Unavailable as exc:
            return [], "unavailable", str(exc)
        except lrcred.LrcredError as exc:
            return [], "error", str(exc)
        _lrcred_cache(track, found)
    return [c for item in found if (c := _lrcred_candidate(track, item)) is not None], "ok", None


# --- a speed edit's original, retimed ------------------------------------------------------------------------------


def _retimed_candidate(track: Track, retimed: lyrics.Retimed) -> Candidate:
    found = retimed.found
    library = found.source == lyrics.RETIMED
    return Candidate(
        id="retimed:library" if library else f"retimed:lrclib:{found.provider_id}", source=found.source,
        current=False, provider_id=found.provider_id, title=retimed.original_title, artist=retimed.original_artist,
        album=None, duration_ms=track.duration_ms, duration_match=None, signature=False, instrumental=False,
        lrc=found.synced, plain=found.plain, ratio=retimed.ratio, ratio_basis=retimed.basis,
        original_track_id=str(retimed.original_track_id) if retimed.original_track_id else None,
    )  # fmt: skip


def _retimed_candidates(db: Session, track: Track) -> list[Candidate]:
    """The original's lyrics retimed to a speed edit: from the library's original, and from LRCLIB."""
    from sonara.services.metadata.enrichment import track_ref

    if lyrics.speed_kind(db, track) is None:
        return []
    out: list[Candidate] = []
    if (own := lyrics.retimed_from_library(db, track)) is not None:
        out.append(_retimed_candidate(track, own))
    if lyrics.settings(db).lrclib_enabled:
        try:
            found = lyrics.retimed_from_lrclib(db, track, track_ref(db, track))
        except lrclib.LrclibError:
            found = None  # LRCLIB's own state is reported with its records
        if found is not None:
            out.append(_retimed_candidate(track, found))
    return out


def _resolve_retimed(db: Session, track: Track, candidate_id: str) -> Candidate:
    if candidate_id == "retimed:library":
        own = lyrics.retimed_from_library(db, track)
        if own is None:
            raise NotFound("The original's lyrics can't be retimed to this recording any more.")
        return _retimed_candidate(track, own)
    record_id = candidate_id.removeprefix("retimed:lrclib:")
    kind = lyrics.speed_kind(db, track)
    if not record_id.isdigit() or kind is None or not track.duration_ms:
        raise ValidationFailed({"candidate": ["unknown lyrics; list them again"]})
    if not lyrics.settings(db).lrclib_enabled:
        raise ServiceUnavailable("Lyrics lookups are turned off on this server.")
    try:
        record = lrclib.get_by_id(record_id)
    except lrclib.LrclibError as exc:
        raise ServiceUnavailable(f"Couldn't reach LRCLIB: {exc}") from exc
    low, high = lyrics.SPEED_RATIOS[kind]
    ratio = record.duration_s * 1000 / track.duration_ms if record is not None and record.duration_s else 0
    found = (
        lyrics.retimed_record(record, ratio, kind) if record is not None and low <= ratio <= high else None
    )
    if found is None:
        raise NotFound("LRCLIB doesn't have these lyrics any more.")
    return _retimed_candidate(track, found)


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
    from sonara.providers.metadata import lrcred

    link = lrcred.page_url(row.provider_id) if row.source == lyrics.LRCRED and row.provider_id else None
    return Candidate(
        id="current", source=row.source or "user", current=True, provider_id=row.provider_id, title=None,
        artist=None, album=None, duration_ms=None, duration_match=None, signature=False,
        instrumental=row.status == "instrumental", lrc=row.synced_lrc, plain=row.plain_text,
        offset_ms=row.offset_ms if row.synced_lrc else 0, locked=row.locked, link=link,
    )  # fmt: skip


def list_for(db: Session, track: Track, *, refresh: bool = False) -> Candidates:
    """Every lyrics this track could use, best first after what's stored now (grouped by the provider order).
    Nothing is saved."""
    current = _current(db.get(TrackLyrics, track.id))
    found, state, error = _lrclib_candidates(db, track, refresh)
    red, red_state, red_error = _lrcred_candidates(db, track, refresh)
    groups: dict[str, list[Candidate]] = {
        "lrclib": found,
        "lrcred": red,
        "retimed": _retimed_candidates(db, track),
    }
    for local in _local_candidates(db, track):
        groups.setdefault(local.source, []).append(local)
    ordered = [c for provider in lyrics.settings(db).provider_order for c in groups.get(provider, [])]
    items: list[Candidate] = []
    seen: dict[tuple[str | None, str | None, bool], int] = {}
    for candidate in [*([current] if current else []), *ordered]:
        key = candidate.content()
        if key in seen:
            # The same lyrics twice (what's stored came from the file or from this record): listed once, with the
            # record's details on the first.
            first = items[seen[key]]
            if first.title is None and candidate.title is not None:
                items[seen[key]] = replace(first, title=candidate.title, artist=candidate.artist,
                                           album=candidate.album, duration_ms=candidate.duration_ms,
                                           duration_match=candidate.duration_match, link=first.link or candidate.link,
                                           ratio=first.ratio or candidate.ratio,
                                           ratio_basis=first.ratio_basis or candidate.ratio_basis,
                                           original_track_id=first.original_track_id or candidate.original_track_id)  # fmt: skip
            continue
        seen[key] = len(items)
        items.append(candidate)
    return Candidates(items=items, lrclib=state, lrclib_error=error, lrcred=red_state, lrcred_error=red_error)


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
    if candidate_id.startswith("retimed:"):
        return _resolve_retimed(db, track, candidate_id)
    kind, _, provider_id = candidate_id.partition(":")
    if kind == "lrcred":
        return _resolve_lrcred(db, track, provider_id)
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


def _resolve_lrcred(db: Session, track: Track, isrc: str) -> Candidate:
    from sonara.providers.metadata import lrcred

    isrc = isrc.upper()
    if not lrcred.ISRC.match(isrc):
        raise ValidationFailed({"candidate": ["unknown lyrics; list them again"]})
    for cached in _lrcred_cache(track) or []:
        if cached.isrc == isrc and (candidate := _lrcred_candidate(track, cached)):
            return candidate
    contact = lyrics.lrcred_contact(lyrics.settings(db))
    if contact is None:
        raise ServiceUnavailable("lrc.red lookups are turned off on this server.")
    try:
        found = lrcred.lyrics(isrc, contact)
    except lrcred.LrcredError as exc:
        raise ServiceUnavailable(f"Couldn't reach lrc.red: {exc}") from exc
    candidate = _lrcred_candidate(track, found) if found is not None else None
    if candidate is None:
        raise NotFound("lrc.red doesn't have these lyrics any more.")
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
    # lrc.red's lyrics stay lrc.red's when retimed by hand: it stays credited, and they're never shared to LRCLIB
    keep_source = unchanged or candidate.source == lyrics.LRCRED
    row = lyrics.store_locked(
        db, track, lrc=lrc, plain=plain, instrumental=instrumental,
        source=candidate.source if keep_source else "user",
        provider_id=candidate.provider_id if keep_source else None,
        language=(keep_language or "").strip()[:16] or None, offset_ms=offset_ms,
    )  # fmt: skip
    return Choice(row=row, candidate=candidate, retimed=not unchanged)


def describe(candidate: Candidate) -> dict[str, Any]:
    out: dict[str, Any] = {"candidate": candidate.id, "source": candidate.source, "kind": candidate.kind}
    if candidate.ratio is not None:
        out.update(ratio=candidate.ratio, ratio_basis=candidate.ratio_basis)
    return out
