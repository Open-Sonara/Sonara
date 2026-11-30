"""Built-in recognition providers: Sonara's own fingerprint database, and AcoustID.

* ``local`` compares the file with identical copies in the library (same checksum) and with every fingerprint
  Sonara has stored for recordings of a compatible duration. A match with an identified library track copies
  that track's identity; a match with a remembered recording gives its MusicBrainz id.
* ``acoustid`` sends the compressed fingerprint and duration to AcoustID (with your own key) and returns the
  MusicBrainz recordings it knows for that audio.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, or_, select

from sonara.models import Album, Artist, AudioFile, RecordingFingerprint, Track
from sonara.providers.metadata import acoustid
from sonara.services import service_keys
from sonara.services.analysis import fingerprint as fp
from sonara.services.library.catalog import role_ids
from sonara.services.metadata import sources
from sonara.services.recognition.base import (
    Candidate,
    RecognitionError,
    RecognitionUnavailable,
    Sample,
    unidentified_reason,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.services.settings import RecognitionSettings

WINDOW_S = 3.0  # durations of the same recording differ by less than this
MAX_COMPARED = 5000  # fingerprints compared per file, nearest durations first
SAME_RECORDING = 0.85
EDIT_DIFFERENCE_S = 7.0  # beyond this the recording is probably a different edit


def confidence(similarity: float) -> float:
    """Map fingerprint similarity (0.5 unrelated … 1.0 identical) to a match confidence."""
    return round(max(0.0, min(1.0, (similarity - 0.5) / 0.45)), 4)


def _names(db: Session, ids: list[uuid.UUID]) -> list[str]:
    if not ids:
        return []
    names = dict(db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(ids))).all())
    return [names[i] for i in ids if i in names]


def track_candidate(db: Session, track_id: uuid.UUID, score: float, *, method: str) -> Candidate | None:
    """A candidate that copies an identified library track's identity."""
    track = db.get(Track, track_id)
    if track is None or unidentified_reason(db, track) is not None:
        return None
    artists = _names(db, role_ids(track, "primary"))
    featured = _names(db, role_ids(track, "featured"))
    album = db.get(Album, track.album_id) if track.album_id else None
    values: dict[str, Any] = {"title": track.title, "artists": artists, "featured_artists": featured,
                              "isrc": track.isrc, "year": track.release_year}  # fmt: skip
    if track.musicbrainz_recording_id:
        values["mb_recording_id"] = str(track.musicbrainz_recording_id)
    effective = sources.resolve(sources.load_sources(db, track.id)).values
    for name in ("genres", "original_year", "composer", "language", "explicit"):
        if effective.get(name) not in (None, "", []):
            values[name] = effective[name]
    if album is not None:
        values["album"] = album.title
        album_artist = db.get(Artist, album.album_artist_id)
        if album_artist is not None:
            values["album_artists"] = [album_artist.name]
    return Candidate(
        provider="local", score=score, method=method, track_id=str(track.id),
        recording_id=str(track.musicbrainz_recording_id) if track.musicbrainz_recording_id else None,
        title=track.title, artist=", ".join(artists) or None, album=album.title if album else None,
        duration_s=track.duration_ms / 1000 if track.duration_ms else None, weight=2,
        values={k: v for k, v in values.items() if v not in (None, "", [])},
    )  # fmt: skip


class LocalProvider:
    id = "local"
    name = "Sonara fingerprint database"
    remote = False

    def enabled(self, cfg: RecognitionSettings) -> bool:
        return True

    def identify(self, db: Session, sample: Sample) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[uuid.UUID] = set()
        if sample.content_hash is not None:
            copies = db.scalars(
                select(AudioFile.track_id)
                .where(AudioFile.content_hash == sample.content_hash, AudioFile.track_id.is_not(None),
                       AudioFile.track_id != sample.track_id, AudioFile.status == "present")
                .distinct()
            )  # fmt: skip
            for track_id in copies:
                if track_id is not None and (
                    candidate := track_candidate(db, track_id, 1.0, method="checksum")
                ):
                    out.append(candidate)
                    seen.add(track_id)
        duration = sample.duration_s
        query = (
            select(RecordingFingerprint.fingerprint, RecordingFingerprint.track_id,
                   RecordingFingerprint.musicbrainz_recording_id, RecordingFingerprint.confidence,
                   RecordingFingerprint.duration_s)
            .where(RecordingFingerprint.algorithm == "chromaprint",
                   RecordingFingerprint.duration_s.between(duration - WINDOW_S, duration + WINDOW_S),
                   or_(RecordingFingerprint.track_id.is_(None), RecordingFingerprint.track_id != sample.track_id),
                   or_(RecordingFingerprint.track_id.is_not(None),
                       RecordingFingerprint.musicbrainz_recording_id.is_not(None)))
            .order_by(func.abs(RecordingFingerprint.duration_s - duration))
            .limit(MAX_COMPARED)
        )  # fmt: skip
        if sample.content_hash is not None:
            query = query.where(RecordingFingerprint.file_sha256 != sample.content_hash)
        for raw, track_id, recording_id, link_confidence, other_duration in db.execute(query):
            if track_id is not None and track_id in seen:
                continue
            values = fp.unpack(raw)
            if fp.quick_similarity(sample.fingerprint, values) < SAME_RECORDING - 0.1:
                continue
            similarity, _ = fp.similarity(sample.fingerprint, values)
            if similarity < SAME_RECORDING:
                continue
            score = confidence(similarity)
            candidate = track_candidate(db, track_id, score, method="fingerprint") if track_id else None
            if candidate is None and recording_id is not None:
                candidate = Candidate(provider="local", score=round(score * min(1.0, link_confidence), 4),
                                      recording_id=str(recording_id), duration_s=other_duration,
                                      values={"mb_recording_id": str(recording_id)})  # fmt: skip
            if candidate is not None:
                out.append(candidate)
                if track_id is not None:
                    seen.add(track_id)
        return out


def _split_artists(artists: list[acoustid.Artist]) -> tuple[list[acoustid.Artist], list[acoustid.Artist]]:
    primary: list[acoustid.Artist] = []
    featured: list[acoustid.Artist] = []
    target = primary
    for artist in artists:
        target.append(artist)
        if any(word in artist.joinphrase.lower() for word in ("feat", "ft.", "featuring")):
            target = featured
    return primary, featured


class AcoustIDProvider:
    id = "acoustid"
    name = "AcoustID"
    remote = True

    def enabled(self, cfg: RecognitionSettings) -> bool:
        return cfg.acoustid and bool(service_keys.get("acoustid_api_key"))

    def identify(self, db: Session, sample: Sample) -> list[Candidate]:
        key = service_keys.get("acoustid_api_key")
        if not key:
            return []
        try:
            if sample.compressed is None:
                duration, sample.compressed = fp.compressed_fingerprint(sample.path)
                sample.duration_s = duration or sample.duration_s
            results = acoustid.lookup(sample.compressed, sample.duration_s, api_key=key)
        except fp.FingerprintError as exc:
            raise RecognitionError(str(exc)) from exc
        except acoustid.Unavailable as exc:
            raise RecognitionUnavailable(str(exc)) from exc
        except acoustid.AcoustIDError as exc:
            raise RecognitionError(str(exc)) from exc
        out = []
        for result in results[:5]:
            for rec in result.recordings[:10]:
                if not rec.title or not rec.artists:
                    continue
                score = result.score
                if rec.duration_s and abs(rec.duration_s - sample.duration_s) > EDIT_DIFFERENCE_S:
                    score *= 0.8  # the same audio inside a longer or shorter edit
                primary, featured = _split_artists(rec.artists)
                values: dict[str, Any] = {"title": rec.title, "artists": [a.name for a in primary],
                                          "mb_recording_id": rec.id}  # fmt: skip
                if featured:
                    values["featured_artists"] = [a.name for a in featured]
                if all(a.id for a in primary):
                    values["mb_artist_ids"] = [a.id for a in primary]
                albums = [title for _, title, kind in rec.release_groups if (kind or "").lower() == "album"]
                out.append(Candidate(
                    provider="acoustid", score=round(score, 4), recording_id=rec.id, title=rec.title,
                    artist=rec.artist, album=next(iter(albums or [t for _, t, _ in rec.release_groups]), None),
                    duration_s=rec.duration_s, weight=len(rec.release_groups), values=values,
                ))  # fmt: skip
        return out
