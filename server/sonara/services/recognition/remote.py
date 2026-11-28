"""Recognition services that identify a short audio clip: AudD and ACRCloud (optional; your own keys).

Unlike Sonara's own fingerprint database and AcoustID, these services need audio: Sonara cuts a short clip (about
15 seconds of mono MP3) with FFmpeg and sends only that clip. They are never required, are asked only after the
free providers weren't conclusive, and one daily limit (``paid_daily_limit`` in the recognition settings) caps how
many requests Sonara sends to them, so a large library can't run up a bill. They also identify what a microphone
hears (:func:`listen`); recordings are converted in a temporary folder, sent, and deleted straight away.

Nothing these services return is stored beyond the identity applied to a track, and none of their own signatures
are kept: Sonara's fingerprint database holds only fingerprints it computed itself.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import subprocess
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from sonara import __version__
from sonara.core.config import get_settings
from sonara.core.errors import Conflict, Forbidden, ValidationFailed
from sonara.core.redis import get_redis
from sonara.services.analysis.decode import ffmpeg_binary
from sonara.services.recognition.base import Candidate, RecognitionError, RecognitionUnavailable, Sample

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.services.settings import RecognitionSettings

logger = logging.getLogger(__name__)

CLIP_S = 15.0
LISTEN_MAX_S = 20.0
LISTEN_MAX_BYTES = 5 * 1024 * 1024
EDIT_DIFFERENCE_S = 7.0
AUDD_SCORE = 0.85  # AudD gives no score: a match goes to review unless its length agrees with the file
AUDD_AGREES = 0.9
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
_SPENT = "recognition:paid:"
_ACR_HOST = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)*\.acrcloud\.(com|cn)$")
_FEATURING = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+", re.I)

# Tests replace these.
transport: httpx.BaseTransport | None = None


def _settings(db: Session) -> RecognitionSettings:
    from sonara.services.settings import RecognitionSettings, get_group

    return get_group(db, "recognition", RecognitionSettings)


# --- spending ----------------------------------------------------------------------------------------------------------


def _day_key() -> str:
    return _SPENT + datetime.now(UTC).strftime("%Y%m%d")


def used_today() -> int:
    try:
        value = get_redis().get(_day_key())
    except Exception:
        return 0
    return int(value or 0)


def _spend(limit: int) -> None:
    """Count one paid request, or refuse when today's limit is reached."""
    try:
        client = get_redis()
        key = _day_key()
        spent = int(client.incr(key))
        if spent == 1:
            client.expire(key, 2 * 86400)
    except Exception as exc:
        raise RecognitionUnavailable("Can't count paid recognition requests right now.") from exc
    if spent > limit:
        raise RecognitionError(f"The daily limit of {limit} paid recognition requests is reached.")


# --- clips -------------------------------------------------------------------------------------------------------------


def _run_ffmpeg(args: list[str]) -> bytes:
    binary = ffmpeg_binary()
    if binary is None:
        raise RecognitionError(
            "FFmpeg isn't installed, so no audio clip can be sent to a recognition service."
        )
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            [binary, "-nostdin", "-hide_banner", "-loglevel", "error", *args],
            capture_output=True, timeout=120, check=False,
        )  # fmt: skip
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise RecognitionError("FFmpeg couldn't cut an audio clip.") from exc
    if done.returncode != 0 or not done.stdout:
        raise RecognitionError("FFmpeg couldn't read the audio.")
    return done.stdout


def _mp3(path: Path, *, start_s: float, length_s: float) -> list[str]:
    return ["-ss", f"{max(0.0, start_s):.2f}", "-t", f"{length_s:.2f}", "-i", str(path), "-vn", "-sn", "-dn",
            "-ac", "1", "-ar", "44100", "-b:a", "128k", "-f", "mp3", "pipe:1"]  # fmt: skip


def clip_of(path: Path, duration_s: float, *, length_s: float = CLIP_S) -> bytes:
    """A short mono MP3 from about a third into the file (the start of short files)."""
    start = duration_s * 0.3 if duration_s > length_s * 2 else 0.0
    return _run_ffmpeg(_mp3(path, start_s=start, length_s=length_s))


def sample_clip(sample: Sample) -> bytes:
    if sample.clip is None:
        sample.clip = clip_of(sample.path, sample.duration_s)
    return sample.clip


def convert_recording(data: bytes, filename: str) -> bytes:
    """Turn a browser recording (WebM/Ogg/MP4…) into a short MP3 clip; the recording is deleted afterwards."""
    suffix = Path(filename or "recording.webm").suffix.lower()
    if suffix not in (".webm", ".ogg", ".oga", ".mp4", ".m4a", ".mp3", ".wav", ".aac", ".opus"):
        suffix = ".webm"
    with tempfile.TemporaryDirectory(prefix="sonara-listen-") as folder:
        source = Path(folder) / f"recording{suffix}"
        source.write_bytes(data)
        try:
            return _run_ffmpeg(_mp3(source, start_s=0.0, length_s=LISTEN_MAX_S))
        except RecognitionError as exc:
            raise ValidationFailed({"audio": [str(exc)]}) from exc


# --- helpers -----------------------------------------------------------------------------------------------------------


def _uuid(value: Any) -> str | None:
    try:
        return str(uuid.UUID(str(value))) if value else None
    except ValueError:
        return None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any, limit: int = 500) -> str | None:
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else None


def _year(value: Any) -> int | None:
    text = str(value or "")
    return int(text[:4]) if text[:4].isdigit() and 1000 <= int(text[:4]) <= 2999 else None


def _split(artist: str | None) -> tuple[list[str], list[str]]:
    if not artist:
        return [], []
    parts = _FEATURING.split(artist, maxsplit=1)
    featured = [a.strip() for a in re.split(r",|&", parts[1]) if a.strip()] if len(parts) > 1 else []
    return [parts[0].strip()], featured


def _adjust(score: float, duration_s: float | None, reference_s: float | None) -> float:
    if reference_s and duration_s and abs(duration_s - reference_s) > EDIT_DIFFERENCE_S:
        return score * 0.8  # the same audio inside a longer or shorter edit
    return score


def _candidate(provider: str, *, score: float, title: str | None, artist: str | None, album: str | None,
               recording_id: str | None, isrc: str | None, duration_s: float | None, year: int | None,
               link: str | None) -> Candidate | None:  # fmt: skip
    if not title or not artist:
        return None
    primary, featured = _split(artist)
    values: dict[str, Any] = {"title": title, "artists": primary}
    if featured:
        values["featured_artists"] = featured
    for key, value in (("album", album), ("isrc", isrc), ("mb_recording_id", recording_id), ("year", year)):
        if value:
            values[key] = value
    return Candidate(provider=provider, provider_name={"audd": "AudD", "acrcloud": "ACRCloud"}.get(provider), score=round(min(1.0, score), 4), recording_id=recording_id, title=title,
                     artist=artist, album=album, duration_s=duration_s, values=values, link=link)  # fmt: skip


def _post(url: str, data: dict[str, str], clip: bytes, field: str, service: str) -> dict[str, Any]:
    try:
        with httpx.Client(transport=transport, timeout=TIMEOUT,
                          headers={"User-Agent": f"Sonara/{__version__}"}) as http:  # fmt: skip
            response = http.post(url, data=data, files={field: ("clip.mp3", clip, "audio/mpeg")})
    except httpx.HTTPError as exc:
        raise RecognitionUnavailable(f"{service} is unreachable.") from exc
    if response.status_code in (429, 500, 502, 503, 504):
        raise RecognitionUnavailable(f"{service} is busy (HTTP {response.status_code}).")
    if response.status_code >= 400:
        raise RecognitionError(f"{service} rejected the request (HTTP {response.status_code}).")
    try:
        body = response.json()
    except ValueError as exc:
        raise RecognitionError(f"{service} returned an unreadable answer.") from exc
    if not isinstance(body, dict):
        raise RecognitionError(f"{service} returned an unreadable answer.")
    return body


# --- AudD --------------------------------------------------------------------------------------------------------------


class AudDProvider:
    id = "audd"
    name = "AudD"
    remote = True
    paid = True
    url = "https://api.audd.io/"

    def configured(self) -> bool:
        token = get_settings().audd_api_token
        return token is not None and bool(token.get_secret_value())

    def enabled(self, cfg: RecognitionSettings) -> bool:
        return cfg.audd and self.configured()

    def identify(self, db: Session, sample: Sample) -> list[Candidate]:
        _spend(_settings(db).paid_daily_limit)
        return self.identify_clip(sample_clip(sample), reference_s=sample.duration_s)

    def identify_clip(self, clip: bytes, *, reference_s: float | None) -> list[Candidate]:
        token = get_settings().audd_api_token
        if token is None:
            return []
        body = _post(self.url, {"api_token": token.get_secret_value(), "return": "musicbrainz,spotify,apple_music"},
                     clip, "file", self.name)  # fmt: skip
        if body.get("status") == "error":
            error = _dict(body.get("error"))
            code, message = error.get("error_code"), _text(error.get("error_message"), 300) or "unknown error"
            if code in (901, 902):
                raise RecognitionUnavailable(f"AudD: {message}")
            raise RecognitionError(f"AudD: {message}")
        result = body.get("result")
        if not isinstance(result, dict):
            return []
        musicbrainz = [m for m in result.get("musicbrainz") or [] if isinstance(m, dict)]
        spotify = _dict(result.get("spotify"))
        apple = _dict(result.get("apple_music"))
        recording = _uuid(musicbrainz[0].get("id")) if musicbrainz else None
        isrc = _text(apple.get("isrc"), 15) or _text((spotify.get("external_ids") or {}).get("isrc"), 15)
        if not isrc and musicbrainz and musicbrainz[0].get("isrcs"):
            isrc = _text((musicbrainz[0].get("isrcs") or [None])[0], 15)
        length_ms = (musicbrainz[0].get("length") if musicbrainz else None) or spotify.get("duration_ms") \
            or apple.get("durationInMillis")  # fmt: skip
        duration = float(length_ms) / 1000 if isinstance(length_ms, int | float) and length_ms > 0 else None
        agrees = (
            reference_s is not None
            and duration is not None
            and abs(duration - reference_s) <= EDIT_DIFFERENCE_S
        )
        candidate = _candidate(
            self.id, score=_adjust(AUDD_AGREES if agrees else AUDD_SCORE, duration, reference_s),
            title=_text(result.get("title")), artist=_text(result.get("artist")), album=_text(result.get("album")),
            recording_id=recording, isrc=isrc, duration_s=duration, year=_year(result.get("release_date")),
            link=_text(result.get("song_link"), 300) if str(result.get("song_link") or "").startswith("https://") else None,
        )  # fmt: skip
        return [candidate] if candidate else []


# --- ACRCloud ----------------------------------------------------------------------------------------------------------


class ACRCloudProvider:
    id = "acrcloud"
    name = "ACRCloud"
    remote = True
    paid = True

    def configured(self) -> bool:
        cfg = get_settings()
        secret = cfg.acrcloud_access_secret
        return bool(cfg.acrcloud_host and _ACR_HOST.match(cfg.acrcloud_host.strip().lower())
                    and cfg.acrcloud_access_key and secret is not None and secret.get_secret_value())  # fmt: skip

    def enabled(self, cfg: RecognitionSettings) -> bool:
        return cfg.acrcloud and self.configured()

    def identify(self, db: Session, sample: Sample) -> list[Candidate]:
        _spend(_settings(db).paid_daily_limit)
        return self.identify_clip(sample_clip(sample), reference_s=sample.duration_s)

    @staticmethod
    def signature(access_key: str, secret: str, timestamp: str) -> str:
        message = "\n".join(("POST", "/v1/identify", access_key, "audio", "1", timestamp))
        return base64.b64encode(hmac.new(secret.encode(), message.encode(), hashlib.sha1).digest()).decode()

    def identify_clip(self, clip: bytes, *, reference_s: float | None) -> list[Candidate]:
        if not self.configured():
            return []
        cfg = get_settings()
        assert cfg.acrcloud_host
        assert cfg.acrcloud_access_key
        assert cfg.acrcloud_access_secret is not None
        key, timestamp = cfg.acrcloud_access_key.strip(), str(int(time.time()))
        data = {"access_key": key, "sample_bytes": str(len(clip)), "timestamp": timestamp, "data_type": "audio",
                "signature_version": "1",
                "signature": self.signature(key, cfg.acrcloud_access_secret.get_secret_value(), timestamp)}  # fmt: skip
        body = _post(
            f"https://{cfg.acrcloud_host.strip().lower()}/v1/identify", data, clip, "sample", self.name
        )
        status = _dict(body.get("status"))
        code, message = status.get("code"), _text(status.get("msg"), 300) or "unknown error"
        if code == 1001:
            return []
        if code in (2005, 3000, 3003, 3015):
            raise RecognitionUnavailable(f"ACRCloud: {message}")
        if code in (3001, 3014):
            raise RecognitionError("ACRCloud rejected the access key or signature.")
        if code != 0:
            raise RecognitionError(f"ACRCloud: {message}")
        music = _dict(body.get("metadata")).get("music")
        music = music if isinstance(music, list) else []
        out: list[Candidate] = []
        for item in music[:5]:
            if not isinstance(item, dict):
                continue
            artists = [
                a.get("name") for a in item.get("artists") or [] if isinstance(a, dict) and a.get("name")
            ]
            raw_score = item.get("score")
            score = min(0.95, float(raw_score) / 100) if isinstance(raw_score, int | float) else 0.7
            length = item.get("duration_ms")
            duration = float(length) / 1000 if isinstance(length, int | float) and length > 0 else None
            external = _dict(item.get("external_ids"))
            meta = _dict(item.get("external_metadata"))
            mb = meta.get("musicbrainz")
            mb_item = mb[0] if isinstance(mb, list) and mb else mb
            recording = _uuid(_dict(_dict(mb_item).get("track")).get("id"))
            album = _dict(item.get("album"))
            candidate = _candidate(
                self.id, score=_adjust(score, duration, reference_s), title=_text(item.get("title")),
                artist=", ".join(str(a) for a in artists) or None, album=_text(album.get("name")),
                recording_id=recording, isrc=_text(external.get("isrc"), 15), duration_s=duration,
                year=_year(item.get("release_date")), link=None,
            )  # fmt: skip
            if candidate:
                out.append(candidate)
        return out


PROVIDERS: tuple[AudDProvider | ACRCloudProvider, ...] = (AudDProvider(), ACRCloudProvider())


# --- the microphone ----------------------------------------------------------------------------------------------------


def _listeners(db: Session) -> list[Any]:
    """Recognition modules that may hear audio (granted recognition:audio)."""
    from sonara.services.recognition.modules import recognizers

    return [m for m in recognizers(db) if m.audio]


def listening(db: Session) -> dict[str, Any]:
    """Whether a recording can be identified here, and with what (modules first, then the paid services)."""
    cfg = _settings(db)
    modules = [m.name for m in _listeners(db)]
    paid = [p.name for p in PROVIDERS if p.enabled(cfg)] if used_today() < cfg.paid_daily_limit else []
    reason = None
    if not cfg.enabled or not cfg.microphone:
        reason = "Recognizing what the microphone hears is turned off."
    elif not modules and not paid and any(p.enabled(cfg) for p in PROVIDERS):
        reason = "Today's limit of paid recognition requests is reached."
    elif not modules and not paid:
        reason = ("No recognition service that can identify a recording is set up (an administrator can add AudD or "
                  "ACRCloud, or a recognition module allowed to hear audio).")  # fmt: skip
    return {"available": reason is None, "reason": reason, "services": [*modules, *paid]}


def free_listeners(db: Session) -> bool:
    """Whether a recognition module (no cost to the operator) can identify microphone recordings."""
    return bool(_listeners(db))


def listen(db: Session, data: bytes, filename: str, *, paid: bool = True) -> dict[str, Any]:
    """Identify a short microphone recording. The audio is converted, sent and forgotten; nothing is stored.
    ``paid`` False skips the paid services (demo guests)."""
    from sonara.services.recognition.service import merge_candidates

    state = listening(db)
    if not state["available"]:
        reason = str(state["reason"])
        if "turned off" in reason:
            raise Forbidden(reason)
        raise Conflict(reason, details={"reason": "unavailable"})
    if not data:
        raise ValidationFailed({"audio": ["the recording is empty"]})
    if len(data) > LISTEN_MAX_BYTES:
        raise ValidationFailed({"audio": ["the recording is too long; a few seconds are enough"]})
    clip = convert_recording(data, filename)
    cfg = _settings(db)
    found: list[Candidate] = []
    used: list[str] = []
    errors: list[str] = []
    for module in _listeners(db):  # free, so asked first
        try:
            found = module.identify_clip(db, clip, LISTEN_MAX_S)
            used.append(module.id)
        except RecognitionError as exc:
            errors.append(f"{module.name}: {exc}")
            continue
        if found:
            break
    for provider in PROVIDERS if paid and not found else ():
        if not provider.enabled(cfg):
            continue
        try:
            _spend(cfg.paid_daily_limit)
            found = provider.identify_clip(clip, reference_s=None)
            used.append(provider.id)
        except RecognitionError as exc:
            errors.append(f"{provider.name}: {exc}")
            continue
        if found:
            break
    candidates = merge_candidates(found)[:5]
    if not candidates and errors and not used:
        raise Conflict("; ".join(errors)[:500], details={"reason": "service_error"})
    return {"status": "matched" if candidates else "no_match", "candidates": candidates, "providers": used,
            "error": "; ".join(errors)[:500] or None}  # fmt: skip


def library_track(db: Session, candidate: Candidate) -> uuid.UUID | None:
    """The library track that is this recording: by MusicBrainz id, ISRC, or a confident title and artist match."""
    from sqlalchemy import select

    from sonara.models import Track
    from sonara.services import matching
    from sonara.services.imports.service import thresholds

    available = Track.available.is_(True)
    if candidate.recording_id:
        found = db.scalar(select(Track.id).where(Track.musicbrainz_recording_id == uuid.UUID(candidate.recording_id),
                                                 available).limit(1))  # fmt: skip
        if found:
            return found
    isrc = candidate.values.get("isrc")
    if isrc:
        found = db.scalar(select(Track.id).where(Track.isrc == str(isrc).upper(), available).limit(1))
        if found:
            return found
    if candidate.title and candidate.artist:
        primary = candidate.values.get("artists") or [candidate.artist]
        result = matching.match(db, matching.TrackRef(title=candidate.title, artists=tuple(primary),
                                                      album=candidate.album), thresholds(db))  # fmt: skip
        if result.decision == "auto" and result.best is not None:
            return result.best[0]
    return None
