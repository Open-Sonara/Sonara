"""Which recording a timeline belongs to (Phase 44, spec §59.26): the times in it fit one recording and no other, so it's never
played to a cover, a remix or a live version of the song.

* :func:`identity`: what the server knows about a song: title, artist, length, the file's SHA-256, ISRC, MusicBrainz recording.
* :func:`find`: the song a file was made for, in this library. The same file first, then the same ISRC or MusicBrainz id,
  then title, artist and length with the matching engine every import uses (``services/matching.py``) and the versions the
  versions engine knows (``quality.verify``). What is another version is never taken; what is only likely is taken with
  ``state`` ``check``: a person looks before it plays.
* :func:`same`: whether two of these are one recording, for people who have it as another track.

Only what the caller's session may see is looked at (restrictions).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from sonara.models import AudioFile, Track
from sonara.services import matching
from sonara.services.quality import verify
from sonara.services.settings import MatchingSettings, get_group
from sonara.services.visualizer.merges import TIMING_MS
from sonara.services.visualizer.timeline_documents import TITLE, Claimed

State = Literal["linked", "check", "none"]
Basis = Literal["file", "isrc", "musicbrainz", "title"]
MAX_CANDIDATES = 5

__all__ = ["Basis", "Candidate", "Match", "State", "find", "identity", "of_claim", "off", "same"]


@dataclass(frozen=True, slots=True)
class Candidate:
    """A song that could be it. ``problem``: why it wasn't taken for sure: ``version`` (another version of the song),
    ``edit`` (much longer or shorter), ``mastering`` (the same performance mastered again), ``length`` (more than a second
    off), ``title`` (only similar), ``unknown`` (not enough is known)."""

    track: Track
    basis: Basis
    score: int
    problem: str | None = None


@dataclass(slots=True)
class Match:
    """``linked``: it is this song. ``check``: probably, somebody should look. ``none``: nothing here is."""

    state: State = "none"
    track: Track | None = None
    basis: Basis | None = None
    candidates: list[Candidate] = field(default_factory=list)


def identity(db: Session, track: Track) -> dict[str, Any]:
    """What is kept with a timeline about the song it's made for."""
    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    digest = audio.content_hash if audio is not None else None
    known = {
        "title": track.title[:TITLE],
        "artist": ", ".join(a.name for a in track.display_artists)[:TITLE],
        "duration_ms": track.duration_ms,
        "isrc": track.isrc.upper() if track.isrc else None,
        "mbid": str(track.musicbrainz_recording_id) if track.musicbrainz_recording_id else None,
        "sha256": digest.hex() if digest else None,
    }
    return {k: v for k, v in known.items() if v is not None}


def of_claim(said: Claimed) -> dict[str, Any]:
    """The same for a song that isn't in this library: what the file says."""
    known = {"title": said.title, "artist": said.artist, "duration_ms": said.duration_ms, "isrc": said.isrc,
             "mbid": said.mbid, "sha256": said.sha256}  # fmt: skip
    return {k: v for k, v in known.items() if v}


def off(made_for: Any, track: Track) -> int | None:
    """How many ms longer the song is now than what the timeline was made for (None: unknown)."""
    before = (made_for or {}).get("duration_ms")
    if not isinstance(before, int | float) or track.duration_ms is None:
        return None
    return track.duration_ms - round(before)


def same(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """One recording: the same file, or the same ISRC or MusicBrainz id and the same length (remasters share an ISRC, and a
    radio edit sometimes does)."""
    if one.get("sha256") and one.get("sha256") == other.get("sha256"):
        return True
    named = any(one.get(k) and one.get(k) == other.get(k) for k in ("isrc", "mbid"))
    lengths = one.get("duration_ms"), other.get("duration_ms")
    return named and None not in lengths and abs(lengths[0] - lengths[1]) <= TIMING_MS  # type: ignore[operator]


# --- finding it again -------------------------------------------------------------------------------------------------------


def _alive() -> Any:
    return Track.deleted_at.is_(None)


def _same_file(db: Session, sha256: str) -> list[Track]:
    files = select(AudioFile.id).where(AudioFile.content_hash == bytes.fromhex(sha256))
    stmt = select(Track).where(Track.primary_audio_file_id.in_(files), _alive())
    return list(
        db.scalars(stmt.order_by(Track.available.desc(), Track.added_at, Track.id).limit(MAX_CANDIDATES))
    )


def _judged(db: Session, said: Claimed, track: Track, basis: Basis, score: int, sure: bool) -> Candidate:
    """Whether this song may be taken: its version first, then its length."""
    veto = verify.version_veto(db, verify.track_versions(db, track), verify.title_versions(said.title)) if said.title else None  # fmt: skip
    if veto is not None:
        return Candidate(track, basis, score, "version" if veto.verdict == "different" else "mastering")
    if said.duration_ms is None or track.duration_ms is None or not said.title:
        return Candidate(track, basis, score, "unknown")
    apart = abs(said.duration_ms - track.duration_ms)
    if basis == "title" and apart > verify.DIFFERENT_DURATION_S * 1000:
        return Candidate(track, basis, score, "edit")
    if apart > TIMING_MS:
        return Candidate(track, basis, score, "length")
    return Candidate(track, basis, score, None if sure else "title")


def _named(db: Session, said: Claimed) -> list[Candidate]:
    """By identifier."""
    ids = [Track.isrc == said.isrc] if said.isrc else []
    if said.mbid:
        ids.append(Track.musicbrainz_recording_id == uuid.UUID(said.mbid))
    if not ids:
        return []
    found = []
    for track in db.scalars(select(Track).where(or_(*ids), _alive()).order_by(Track.id).limit(20)):
        basis: Basis = "isrc" if said.isrc and track.isrc == said.isrc else "musicbrainz"
        found.append(_judged(db, said, track, basis, 100, sure=True))
    return found


def _titled(db: Session, said: Claimed, cfg: MatchingSettings) -> list[Candidate]:
    if not said.title:
        return []
    artists = (said.artist,) if said.artist else ()  # the matching engine takes "A, B" apart itself
    ref = matching.TrackRef(title=said.title, artists=artists, duration_ms=said.duration_ms)
    found = []
    for track in matching.find_candidates(db, ref):
        scored = matching.score(ref, matching.Candidate(
            title=track.title, artists=[a.name for a in track.display_artists], album=None, duration_ms=track.duration_ms,
            version_tags=list(track.version_tags or []), track_id=track.id))  # fmt: skip
        if scored.factors.get("version_mismatch"):
            found.append(Candidate(track, "title", scored.score, "version"))
        elif scored.score >= cfg.review_threshold:
            sure = (
                scored.score >= cfg.auto_threshold and not scored.factors.get("fuzzy_title") and bool(artists)
            )
            found.append(_judged(db, said, track, "title", scored.score, sure))
    return found


# What is most likely it, when nothing is sure
_ORDER = {None: 0, "length": 1, "mastering": 2, "title": 3, "unknown": 4, "edit": 8, "version": 9}
NEVER = ("edit", "version")  # another recording: only a person can choose it


def find(db: Session, said: Claimed) -> Match:
    """The song this was made for, with others that could be it."""
    if said.sha256:
        for track in _same_file(db, said.sha256):
            return Match("linked", track, "file", [Candidate(track, "file", 100)])
    cfg = get_group(db, "matching", MatchingSettings)
    found = _named(db, said)
    if not any(c.problem is None for c in found):
        seen = {c.track.id for c in found}
        found += [c for c in _titled(db, said, cfg) if c.track.id not in seen]

    def rank(c: Candidate) -> tuple[Any, ...]:
        apart = abs((c.track.duration_ms or 0) - (said.duration_ms or 0))
        return _ORDER[c.problem], -c.score, not c.track.available, apart, str(c.track.id)

    found.sort(key=rank)
    if not found or found[0].problem in NEVER:
        return Match(candidates=found[:MAX_CANDIDATES])
    best = found[0]
    return Match("check" if best.problem else "linked", best.track, best.basis, found[:MAX_CANDIDATES])
