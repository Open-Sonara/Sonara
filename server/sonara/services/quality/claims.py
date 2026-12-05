"""QU: quality claims of a candidate before download (QD13), always labelled ``claimed``. yt-dlp ``describe``
formats for the top candidates only (within the search budget), Internet Archive format and source fields, Jamendo,
feed MIME types. Catalog availability is never a quality claim. The normalized keys are ``facts.CLAIM_KEYS``
(``codec``, ``codec_profile``, ``container``, ``bitrate_kbps``, ``sample_rate_hz``, ``bit_depth``, ``channels``,
``lossless``, ``duration_ms``, ``size_bytes``) plus ``source`` (where the claim came from); ``facts.from_claims``
turns them into :class:`~.types.FileFacts`.

What each provider claims, and why it is only a claim:

- ``youtube``: the search says nothing about formats. :func:`describe` asks yt-dlp which audio format the download
  would pick (``-f bestaudio/best``, the same selection the download makes) and keeps that format's codec, average
  bitrate, sample rate, channels and size. YouTube never delivers lossless audio.
- ``internet_archive``: the item's file ``format`` label ("Flac", "24bit Flac", "VBR MP3", …), its ``size``,
  ``length`` and ``bitrate`` (derivatives), and ``source`` (original or derivative).
- ``jamendo``: the download Jamendo offers (``audiodownload``) is its MP3 ("mp32", variable bitrate).
- ``soundcloud``: the artist's original upload (``original_format``, ``original_content_size``).
- ``feed``: the enclosure's MIME type and length.
- ``inbox`` / ``library``: the file's header as read by the tag reader (claimed until Sonara Quality measures it).
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.facts import CLAIM_KEYS

if TYPE_CHECKING:
    from sonara.models import QualityUpgradeCandidate

KEYS = (*CLAIM_KEYS, "source")
# Internet Archive file formats -> (codec, container, lossless, bit depth, bitrate kbps)
_ARCHIVE: dict[str, tuple[str, str, bool, int | None, int | None]] = {
    "flac": ("flac", "flac", True, None, None),
    "24bit flac": ("flac", "flac", True, 24, None),
    "vbr mp3": ("mp3", "mp3", False, None, None),
    "mp3": ("mp3", "mp3", False, None, None),
    "128kbps mp3": ("mp3", "mp3", False, None, 128),
    "64kbps mp3": ("mp3", "mp3", False, None, 64),
    "ogg vorbis": ("vorbis", "ogg", False, None, None),
    "wave": ("pcm", "wav", True, None, None),
    "aiff": ("pcm", "aiff", True, None, None),
    "apple lossless audio": ("alac", "mp4", True, None, None),
    "m4a": ("aac", "mp4", False, None, None),
    "opus": ("opus", "ogg", False, None, None),
}
# yt-dlp's audio codec ids -> (codec, profile)
_YTDLP_CODECS = {"mp4a.40.2": ("aac", "lc"), "mp4a.40.5": ("aac", "he_aac"), "mp4a.40.29": ("aac", "he_aac_v2"),
                 "mp4a.40.34": ("mp3", None), "opus": ("opus", None), "vorbis": ("vorbis", None),
                 "flac": ("flac", None), "mp3": ("mp3", None), "ac-3": ("ac3", None), "ec-3": ("eac3", None)}  # fmt: skip
# the container the download keeps the audio in (``--extract-audio --audio-format best`` never re-encodes)
_EXTRACTED = {"opus": "ogg", "vorbis": "ogg", "aac": "mp4", "mp3": "mp3", "flac": "flac"}
# SoundCloud's original formats and feed MIME types -> (codec, container)
_SOUNDCLOUD = {"wav": ("pcm", "wav"), "aiff": ("pcm", "aiff"), "aif": ("pcm", "aiff"), "flac": ("flac", "flac"),
               "mp3": ("mp3", "mp3"), "m4a": ("aac", "mp4"), "aac": ("aac", "adts"), "ogg": ("vorbis", "ogg"),
               "opus": ("opus", "ogg"), "alac": ("alac", "mp4")}  # fmt: skip
_MIME = {"audio/mpeg": ("mp3", "mp3"), "audio/mp3": ("mp3", "mp3"), "audio/flac": ("flac", "flac"),
         "audio/x-flac": ("flac", "flac"), "audio/mp4": ("aac", "mp4"), "audio/x-m4a": ("aac", "mp4"),
         "audio/m4a": ("aac", "mp4"), "audio/aac": ("aac", "adts"), "audio/opus": ("opus", "ogg"),
         "audio/wav": ("pcm", "wav"), "audio/x-wav": ("pcm", "wav"), "audio/wave": ("pcm", "wav"),
         "audio/aiff": ("pcm", "aiff"), "audio/x-aiff": ("pcm", "aiff"), "audio/ogg": (None, "ogg"),
         "audio/vorbis": ("vorbis", "ogg")}  # fmt: skip
_CLOCK = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{1,2}(?:\.\d+)?)$")


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return round(number) if number > 0 else None


def _seconds(value: Any) -> float | None:
    """Seconds from ``123.4``, ``"123.4"`` or ``"2:03"`` / ``"1:02:03"`` (the Internet Archive writes both)."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    match = _CLOCK.match(text)
    if match:
        hours, minutes, seconds = match.groups()
        return int(hours or 0) * 3600 + int(minutes) * 60 + float(seconds)
    try:
        number = float(text)
    except ValueError:
        return None
    return number if number > 0 else None


def _codec(name: Any) -> str | None:
    from sonara.services.library.tags import normalize_codec

    value = normalize_codec(str(name) if name else None)
    return None if value == "unknown" else value


def _container(name: Any) -> str | None:
    from sonara.services.library.tags import normalize_container

    value = normalize_container(str(name) if name else None)
    return None if value == "unknown" else value


def _lossless(codec: str | None) -> bool | None:
    if codec is None:
        return None
    from sonara.services.library.tags import LOSSLESS_CODECS

    return codec in LOSSLESS_CODECS


def _youtube(raw: dict[str, Any]) -> dict[str, Any]:
    fmt = raw
    requested = raw.get("requested_formats")
    if isinstance(requested, list):  # a video and an audio format: the audio one is what extraction keeps
        audio = [f for f in requested if isinstance(f, dict) and str(f.get("acodec") or "none") != "none"]
        if audio:
            fmt = audio[-1]
    acodec = str(fmt.get("acodec") or "").lower()
    if not acodec or acodec == "none":
        return {}
    codec, profile = _YTDLP_CODECS.get(acodec, (None, None))
    if codec is None:
        codec = _codec(acodec.split(".")[0])
    seconds = _seconds(raw.get("duration"))
    return {"codec": codec, "codec_profile": profile, "container": _EXTRACTED.get(codec or ""),
            "bitrate_kbps": _int(fmt.get("abr") or fmt.get("tbr")), "sample_rate_hz": _int(fmt.get("asr")),
            "channels": _int(fmt.get("audio_channels")), "lossless": _lossless(codec),
            "size_bytes": _int(fmt.get("filesize") or fmt.get("filesize_approx")),
            "duration_ms": int(seconds * 1000) if seconds else None,
            "format": str(fmt.get("format_id") or "")[:32] or None, "source": "yt_dlp_format"}  # fmt: skip


def _archive(raw: dict[str, Any]) -> dict[str, Any]:
    label = str(raw.get("format") or "").strip()
    known = _ARCHIVE.get(label.lower())
    if known is None:
        return {"format": label[:32] or None, "source": "archive_file"} if label else {}
    codec, container, lossless, bit_depth, bitrate = known
    seconds = _seconds(raw.get("length"))
    return {"codec": codec, "container": container, "lossless": lossless, "bit_depth": bit_depth,
            "bitrate_kbps": bitrate or _int(raw.get("bitrate")), "size_bytes": _int(raw.get("size")),
            "sample_rate_hz": _int(raw.get("samplerate") or raw.get("sample_rate")),
            "duration_ms": int(seconds * 1000) if seconds else None, "format": label[:32],
            "source": "archive_original" if raw.get("source") == "original" else "archive_derivative"}  # fmt: skip


def _jamendo(raw: dict[str, Any]) -> dict[str, Any]:
    if not raw.get("audiodownload_allowed") or not str(raw.get("audiodownload") or "").startswith("https://"):
        return {}  # nothing to download, so nothing is claimed
    seconds = _seconds(raw.get("duration"))
    return {"codec": "mp3", "container": "mp3", "lossless": False, "format": "mp32",
            "duration_ms": int(seconds * 1000) if seconds else None, "source": "jamendo_download"}  # fmt: skip


def _soundcloud(raw: dict[str, Any]) -> dict[str, Any]:
    if not raw.get("downloadable"):
        return {}  # the stream isn't what a download delivers: no claim without a download
    original = str(raw.get("original_format") or "").strip().lower()
    codec, container = _SOUNDCLOUD.get(original, (None, None))
    duration = _int(raw.get("duration"))  # milliseconds
    return {"codec": codec, "container": container, "lossless": _lossless(codec),
            "size_bytes": _int(raw.get("original_content_size")), "duration_ms": duration,
            "format": original[:32] or None, "source": "soundcloud_original"}  # fmt: skip


def _feed(raw: dict[str, Any]) -> dict[str, Any]:
    mime = str(raw.get("mime") or raw.get("type") or "").split(";")[0].strip().lower()
    codec, container = _MIME.get(mime, (None, None))
    if codec is None and container is None:
        return {}
    return {"codec": codec, "container": container, "lossless": _lossless(codec),
            "size_bytes": _int(raw.get("length") or raw.get("size_bytes")), "format": mime[:32],
            "source": "feed_enclosure"}  # fmt: skip


def _file(raw: dict[str, Any]) -> dict[str, Any]:
    """A file's header as the tag reader saw it (``AudioMetadata`` fields or an ``audio_files`` row's)."""
    from sonara.services.library.tags import normalize_profile

    codec = _codec(raw.get("codec"))
    lossless = raw.get("lossless")
    return {"codec": codec, "codec_profile": normalize_profile(raw.get("codec_profile")),
            "container": _container(raw.get("container")), "bitrate_kbps": _int(raw.get("bitrate_kbps")),
            "sample_rate_hz": _int(raw.get("sample_rate_hz")), "bit_depth": _int(raw.get("bit_depth")),
            "channels": _int(raw.get("channels")),
            "lossless": bool(lossless) if lossless is not None else _lossless(codec),
            "size_bytes": _int(raw.get("size_bytes")), "duration_ms": _int(raw.get("duration_ms")),
            "source": "file_header"}  # fmt: skip


_NORMALIZERS = {"youtube": _youtube, "internet_archive": _archive, "jamendo": _jamendo,
                "soundcloud": _soundcloud, "feed": _feed, "inbox": _file, "library": _file}  # fmt: skip


def clean(claimed: dict[str, Any] | None) -> dict[str, Any]:
    """Only the normalized keys with a value (what ``quality_upgrade_candidates.claimed`` stores)."""
    return {k: v for k, v in (claimed or {}).items() if k in KEYS and v is not None and v != ""}


def normalize(raw: dict[str, Any], *, provider: str) -> dict[str, Any]:
    """A provider's raw format description → normalized claims (codec names through ``tags.normalize_codec``). Pure."""
    fn = _NORMALIZERS.get(provider)
    claimed = clean(fn(raw or {})) if fn is not None else {}
    claimed["provider"] = provider
    return claimed


def describe(db: Session, candidate: QualityUpgradeCandidate) -> dict[str, Any]:
    """Fetch richer claims for one candidate where the provider offers them (spends the search budget); stores them
    in ``candidate.claimed`` and returns them."""
    del db  # the caller (the search job) counts the request against Quality's search budget
    if candidate.source != "provider" or candidate.provider != "youtube" or not candidate.url:
        return dict(candidate.claimed or {})
    claimed = normalize(_ytdlp_json(candidate.url), provider="youtube")
    if len(claimed) > 1:  # more than the provider: keep what it described
        candidate.claimed = claimed
    return dict(candidate.claimed or {})


def describe_url(provider: str, url: str) -> dict[str, Any]:
    """The claims of one provider result before it is a candidate (the search job describes its top YouTube results
    so ranking sees their formats). Others already carry their claims from the search."""
    if provider != "youtube":
        return {"provider": provider}
    return normalize(_ytdlp_json(url), provider="youtube")


def _ytdlp_json(url: str) -> dict[str, Any]:
    """yt-dlp's description of the audio format the download would pick, without downloading. The URL is parsed by
    the provider first (only canonical video links reach yt-dlp, after ``--``; no shell)."""
    from sonara.providers.acquisition import registry

    provider = registry.get("youtube")
    ref = provider.parse(url)
    runner = getattr(provider, "_run_json", None)
    if runner is None or ref.kind != "video":
        return {}
    workdir = Path(tempfile.gettempdir()) / "sonara-describe"
    data = runner(["--dump-single-json", "--no-playlist", "--skip-download", "-f", "bestaudio/best", "--",
                   ref.canonical_url], workdir)  # fmt: skip
    return data if isinstance(data, dict) else {}


__all__ = ["KEYS", "clean", "describe", "describe_url", "normalize"]
