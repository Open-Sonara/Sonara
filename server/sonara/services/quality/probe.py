"""QA: cheap technical probing on import and scan (§52.3): codec profile, bitrate mode, encoder, channel layout, FLAC
STREAMINFO MD5, header sample counts, ``lossless_basis`` "header", container/extension mismatches (reported, never
renamed) and unsupported formats. No decoding here (that's :mod:`.analysis` and :mod:`.integrity`).

The foundation already normalizes FFprobe codec and container names (``tags.normalize_codec``/``normalize_container``)
and fills ``codec_profile``/``channel_layout`` from FFprobe and ``lossless_basis`` "codec" on import and scan; QA
extends that through these functions. Changing ``SUPPORTED_EXTENSIONS`` is a module protocol change.

What runs where (all header reads, never a decode):

* **scans** read the extras Mutagen already parsed (bitrate mode, encoder, AAC profile) inside
  ``tags.read_metadata``: no extra file access, no subprocess per file;
* **imports** (downloads, the Inbox, compilations: ``library.ingest``) run :func:`probe_file` once per file when
  ``quality.probe_on_import`` is on (FFprobe's header parse plus Mutagen's);
* **analysis and verification** probe the file they are about to decode (:func:`headers`).

A file whose extension doesn't match its container is reported (``extension_mismatch``), never renamed; a format
Sonara can't decode is reported (``unsupported``), never deleted or changed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import mutagen
from sqlalchemy.orm import Session

from sonara.services.library.tags import (
    LOSSLESS_CODECS,
    UNSUPPORTED_AUDIO_EXTENSIONS,
    normalize_codec,
    normalize_container,
    normalize_profile,
)
from sonara.services.library.tags import _environment_error as _environment_error
from sonara.services.quality.types import ProbeResult

if TYPE_CHECKING:
    from sonara.models import AudioFile

logger = logging.getLogger("sonara.quality.probe")

# The containers each supported extension may hold (FFprobe/Mutagen names as Sonara stores them).
EXTENSION_CONTAINERS: dict[str, frozenset[str]] = {
    ".mp3": frozenset({"mp3"}),
    ".flac": frozenset({"flac", "ogg"}),
    ".m4a": frozenset({"mp4"}),
    ".m4b": frozenset({"mp4"}),
    ".mp4": frozenset({"mp4"}),
    ".alac": frozenset({"mp4"}),
    ".aac": frozenset({"adts", "mp4"}),
    ".opus": frozenset({"ogg"}),
    ".ogg": frozenset({"ogg"}),
    ".oga": frozenset({"ogg"}),
    ".wav": frozenset({"wav", "w64"}),
    ".aif": frozenset({"aiff"}),
    ".aiff": frozenset({"aiff"}),
    ".wma": frozenset({"asf"}),
    ".ape": frozenset({"ape"}),
    ".wv": frozenset({"wavpack"}),
    ".mpc": frozenset({"mpc"}),
    ".dsf": frozenset({"dsf"}),
}
# Header formats whose parsed header is evidence of losslessness beyond the codec name (Mutagen class names).
_LOSSLESS_HEADERS = frozenset({"FLAC", "OggFLAC", "MonkeysAudio", "WavPack", "WAVE", "AIFF", "DSF"})
_WAVPACK_HYBRID = 0x8  # the "hybrid" flag of a WavPack block header
_MP4_PROFILES = {1: "main", 2: "lc", 3: "ssr", 4: "ltp", 5: "he_aac", 23: "ld", 29: "he_aac_v2", 39: "eld"}


@dataclass(slots=True)
class Headers:
    """Everything the headers of one file say (FFprobe and Mutagen), for analysis and verification. Claims, not
    measurements: nothing was decoded."""

    probe: ProbeResult
    sample_rate_hz: int | None = None
    channels: int | None = None
    bit_depth: int | None = None
    bitrate_kbps: int | None = None
    duration_ms: int | None = None  # the header's claim (Mutagen's when it reads the format, else FFprobe's)
    header_authoritative: bool = (
        False  # the duration comes from a count the encoder wrote (STREAMINFO, Xing …)
    )
    size_bytes: int | None = None
    sample_format: str | None = None
    integer_source: bool = (
        False  # integer PCM samples (lossless and PCM formats): effective bit depth applies
    )
    ffprobe_ran: bool = False
    ffprobe_error: str | None = None
    mutagen_kind: str | None = None
    mutagen_error: str | None = None
    mutagen_duration_ms: int | None = None
    ffprobe_duration_ms: int | None = None
    audio_streams: int = 0
    tags: dict[str, Any] = field(default_factory=dict)

    def claims(self) -> dict[str, Any]:
        """``audio_analysis_results.claims``: what the headers and tags claim (``facts.CLAIM_KEYS`` plus the probe's
        extras)."""
        p = self.probe
        values: dict[str, Any] = {
            "codec": p.codec, "codec_profile": p.codec_profile, "container": p.container,
            "bitrate_kbps": self.bitrate_kbps, "sample_rate_hz": self.sample_rate_hz, "bit_depth": self.bit_depth,
            "channels": self.channels, "lossless": p.lossless, "size_bytes": self.size_bytes,
            "duration_ms": self.duration_ms, "format": p.container, "bitrate_mode": p.bitrate_mode,
            "encoder": p.encoder, "channel_layout": p.channel_layout, "flac_md5": bool(p.flac_md5),
            "header_samples": p.header_samples, "header_authoritative": self.header_authoritative,
            "extension_mismatch": p.extension_mismatch, "unsupported": p.unsupported,
        }  # fmt: skip
        return {k: v for k, v in values.items() if v is not None}


def _mutagen(path: Path) -> tuple[Any | None, str | None]:
    """(Mutagen's object or None, an error message). A local OSError (with an errno) propagates."""
    try:
        return mutagen.File(path), None
    except (mutagen.MutagenError, OSError, ValueError, EOFError, KeyError, IndexError, TypeError) as exc:
        environment = _environment_error(exc)
        if environment is not None:
            raise environment from exc
        return None, f"{type(exc).__name__}: {exc}"[:300].replace(str(path), "the file")


def _int(value: Any, upper: int = 10_000_000) -> int | None:
    try:
        number = int(float(str(value)))
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= upper else None


def _clean(value: Any, limit: int = 100) -> str | None:
    text = " ".join(str(value or "").split())
    return text[:limit] or None


def _wavpack_hybrid(path: Path) -> bool | None:
    """Whether a WavPack file is hybrid (lossy, unless its correction file is used, which FFmpeg doesn't): flag 0x8
    of the first block header. None when the header isn't where it should be."""
    try:
        with path.open("rb") as fh:
            head = fh.read(32)
    except OSError as exc:
        if exc.errno is not None:
            raise
        return None
    if len(head) < 28 or head[:4] != b"wvpk":
        return None
    return bool(int.from_bytes(head[24:28], "little") & _WAVPACK_HYBRID)


def mutagen_extras(audio: Any) -> dict[str, Any]:
    """Technical extras a Mutagen object already holds (no file access): ``bitrate_mode``, ``encoder``,
    ``codec_profile`` (AAC object type), ``flac_md5``, ``header_samples`` and whether the duration is a count the
    encoder wrote (``authoritative``). Used by scans (``tags.read_metadata``) and :func:`headers`."""
    out: dict[str, Any] = {}
    if audio is None:
        return out
    kind = type(audio).__name__
    info = getattr(audio, "info", None)
    tags = getattr(audio, "tags", None)
    try:
        if kind in ("MP3", "EasyMP3") and info is not None:
            mode = getattr(getattr(info, "bitrate_mode", None), "name", None)
            out["bitrate_mode"] = {"CBR": "cbr", "VBR": "vbr", "ABR": "abr"}.get(str(mode), "unknown")
            encoder = _clean(getattr(info, "encoder_info", None))
            if not encoder and tags is not None and "TSSE" in tags:
                encoder = _clean(tags["TSSE"])
            if encoder:
                out["encoder"] = encoder
            out["authoritative"] = not getattr(info, "sketchy", True)
        elif kind in ("MP4", "EasyMP4") and info is not None:
            codec = str(getattr(info, "codec", "") or "").lower()
            if codec.startswith("mp4a.40."):
                with_type = _int(codec.rsplit(".", 1)[-1], 99)
                if with_type in _MP4_PROFILES:
                    out["codec_profile"] = _MP4_PROFILES[with_type]
            if tags is not None and "©too" in tags:
                out["encoder"] = _clean(tags["©too"][0] if tags["©too"] else None)
            out["authoritative"] = True
        elif kind in ("FLAC", "OggFLAC") and info is not None:
            signature = int(getattr(info, "md5_signature", 0) or 0)
            if signature:
                out["flac_md5"] = f"{signature:032x}"
            total = int(getattr(info, "total_samples", 0) or 0)
            if total:
                out["header_samples"] = total
                out["authoritative"] = True
            vendor = getattr(tags, "vendor", None) if tags is not None else None
            if vendor:
                out["encoder"] = _clean(vendor)
        elif kind in ("OggVorbis", "OggOpus") and tags is not None:
            vendor = getattr(tags, "vendor", None)
            if vendor:
                out["encoder"] = _clean(vendor)
            out["bitrate_mode"] = "unknown"
        elif kind in ("WAVE", "AIFF", "WavPack", "MonkeysAudio", "DSF") and info is not None:
            length, rate = getattr(info, "length", None), getattr(info, "sample_rate", None)
            if length and rate:
                out["header_samples"] = round(length * rate)
                out["authoritative"] = True
    except Exception:  # a malformed tag never breaks probing
        logger.debug("mutagen extras not read", exc_info=True)
    return {k: v for k, v in out.items() if v is not None}


def _expected_mismatch(extension: str | None, container: str | None) -> str | None:
    if not extension or not container or container == "unknown":
        return None
    expected = EXTENSION_CONTAINERS.get(extension.lower())
    if expected is None or container in expected:
        return None
    return container


def headers(path: Path, *, extension: str | None = None) -> Headers:
    """What one local file's headers say (FFprobe, when installed, and Mutagen). Never raises for a bad file; a
    local OSError (the storage didn't answer) propagates."""
    from sonara.services.quality import decoding

    st = path.stat()
    extension = (extension or path.suffix or "").lower() or None
    audio, mutagen_error = _mutagen(path)
    kind = type(audio).__name__ if audio is not None else None
    extras = mutagen_extras(audio)
    info = getattr(audio, "info", None)
    data = decoding.ffprobe_json(path)
    h = Headers(probe=ProbeResult(), size_bytes=st.st_size, mutagen_kind=kind, mutagen_error=mutagen_error,
                ffprobe_ran=data is not None)  # fmt: skip
    p = h.probe
    stream = (data or {}).get("stream") if data else None
    fmt = (data or {}).get("format") or {} if data else {}
    if data is not None:
        h.ffprobe_error = data.get("error")
        h.audio_streams = int(data.get("audio_streams") or 0)
    if stream:
        p.codec = normalize_codec(str(stream.get("codec_name") or ""))
        p.container = normalize_container(str(fmt.get("format_name") or ""))
        p.codec_profile = normalize_profile(stream.get("profile"))
        layout = _clean(stream.get("channel_layout"), 32)
        p.channel_layout = layout
        h.sample_rate_hz = _int(stream.get("sample_rate"))
        h.channels = _int(stream.get("channels"), 64)
        h.bit_depth = _int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample"), 64)
        h.sample_format = _clean(stream.get("sample_fmt"), 16)
        duration = stream.get("duration") or fmt.get("duration")
        if duration:
            h.ffprobe_duration_ms = _int(float(duration) * 1000, 10**10)
        bit_rate = stream.get("bit_rate") or fmt.get("bit_rate")
        if bit_rate:
            h.bitrate_kbps = _int(int(float(bit_rate)) / 1000, 100_000)
        encoder = (stream.get("tags") or {}).get("encoder") or (fmt.get("tags") or {}).get("encoder")
        if encoder:
            p.encoder = _clean(encoder)
        h.tags = {k: v for k, v in (fmt.get("tags") or {}).items() if isinstance(v, str)}
    if audio is not None and info is not None:
        from sonara.services.library.tags import _codec

        codec, container = _codec(audio)
        if not p.codec or p.codec == "unknown":
            p.codec = codec
        if not p.container or p.container == "unknown":
            p.container = container
        length = getattr(info, "length", None)
        h.mutagen_duration_ms = int(length * 1000) if length else None
        h.sample_rate_hz = h.sample_rate_hz or (getattr(info, "sample_rate", None) or None)
        h.channels = h.channels or (getattr(info, "channels", None) or None)
        h.bit_depth = h.bit_depth or (getattr(info, "bits_per_sample", None) or None)
        if not h.bitrate_kbps and getattr(info, "bitrate", None):
            h.bitrate_kbps = int(info.bitrate / 1000)
    for key in ("bitrate_mode", "codec_profile"):
        if extras.get(key) and not getattr(p, key):
            setattr(p, key, extras[key])
    if extras.get("encoder"):
        p.encoder = extras[
            "encoder"
        ]  # Mutagen's (LAME header, vendor string) is more specific than FFprobe's
    p.flac_md5 = extras.get("flac_md5")
    h.header_authoritative = bool(extras.get("authoritative"))
    h.duration_ms = h.mutagen_duration_ms or h.ffprobe_duration_ms
    if extras.get("header_samples"):
        p.header_samples = int(extras["header_samples"])
    elif h.header_authoritative and h.duration_ms and h.sample_rate_hz:
        p.header_samples = round(h.duration_ms * h.sample_rate_hz / 1000)
    # losslessness from the headers: the codec FFprobe identified in the stream, or a lossless format's header
    if p.codec and p.codec != "unknown":
        p.lossless = p.codec in LOSSLESS_CODECS
        if stream or kind in _LOSSLESS_HEADERS:
            p.lossless_basis = "header"
    if p.codec == "wavpack":
        hybrid = _wavpack_hybrid(path)
        if hybrid:
            p.lossless, p.lossless_basis, p.codec_profile = False, "header", "hybrid"
    if stream:  # integer samples (s16, s32 …), not float or DSD: the effective bit depth means something
        integer = (h.sample_format or "").startswith(("s16", "s24", "s32", "u8", "s8"))
        h.integer_source = bool(p.lossless) and p.codec != "dsd" and integer
    else:
        h.integer_source = bool(p.lossless) and p.codec in ("flac", "alac", "pcm", "wavpack", "ape")
    # what doesn't fit
    p.extension_mismatch = _expected_mismatch(extension, p.container)
    # unsupported: a format Sonara doesn't handle (its extension, or a codec this FFmpeg can't decode); a file nobody
    # can parse is damaged, not unsupported (integrity calls it unreadable_header or no_audio_stream)
    if stream and str(stream.get("codec_name") or "") in ("", "none", "unknown"):
        p.unsupported = "The audio codec isn't one this server's FFmpeg can decode."
    elif extension in UNSUPPORTED_AUDIO_EXTENSIONS and not stream:
        p.unsupported = f"Sonara doesn't catalogue {extension} files."
    return h


def probe_file(path: Path, *, extension: str | None = None) -> ProbeResult:
    """Header facts of a local file (FFprobe + Mutagen, no decode). ``extension`` is the name's extension (lower
    case, with the dot) to detect a container that doesn't match it. Never raises for a bad file: ``unsupported`` or
    an empty result says so. A local ``OSError`` propagates (the caller reports ``unavailable``, never corrupt)."""
    return headers(path, extension=extension).probe


def apply(audio: AudioFile, result: ProbeResult) -> None:
    """Copy a probe into the ``audio_files`` columns (``codec_profile``, ``bitrate_mode``, ``encoder``,
    ``channel_layout``; ``lossless``/``lossless_basis`` "header" when the probe decided losslessness and the current
    basis isn't "decoded"). Never changes ``codec``/``container`` set by the scanner unless they were "unknown"."""
    if result.codec_profile:
        audio.codec_profile = result.codec_profile[:32]
    if result.bitrate_mode in ("cbr", "vbr", "abr", "unknown"):
        audio.bitrate_mode = result.bitrate_mode
    if result.encoder:
        audio.encoder = result.encoder[:100]
    if result.channel_layout:
        audio.channel_layout = result.channel_layout[:32]
    if (
        result.lossless is not None
        and result.lossless_basis == "header"
        and audio.lossless_basis != "decoded"
    ):
        audio.lossless = bool(result.lossless)
        audio.lossless_basis = "header"
    if result.codec and result.codec != "unknown" and (not audio.codec or audio.codec == "unknown"):
        audio.codec = result.codec[:24]
    if (
        result.container
        and result.container != "unknown"
        and (not audio.container or audio.container == "unknown")
    ):
        audio.container = result.container[:24]


def probe_audio(db: Session, audio: AudioFile, *, allow_fetch: bool = False) -> ProbeResult:
    """Probe one catalogued file through ``media.pass_for(db, audio, ("quality",), allow_fetch=…)`` and
    :func:`apply` it (flushed). Remote files are only fetched when ``allow_fetch`` (a background purpose, so Phase 34
    budgets apply)."""
    from pathlib import PurePosixPath

    from sonara.services.storage import media

    with media.pass_for(db, audio, ("quality",), allow_fetch=allow_fetch) as path:
        result = probe_file(path, extension=PurePosixPath(audio.relative_path).suffix.lower() or None)
    apply(audio, result)
    db.flush()
    return result


def is_unavailable(exc: BaseException) -> bool:
    """Whether an exception means "the bytes couldn't be read right now" (a storage outage, a local OSError with an
    errno, a budget), never that the file is damaged."""
    from sonara.services.storage.base import StorageError
    from sonara.services.storage.media import MediaUnavailable

    if isinstance(exc, MediaUnavailable | StorageError):
        return True
    return _environment_error(exc) is not None


__all__ = [
    "EXTENSION_CONTAINERS",
    "UNSUPPORTED_AUDIO_EXTENSIONS",
    "Headers",
    "apply",
    "headers",
    "is_unavailable",
    "mutagen_extras",
    "probe_audio",
    "probe_file",
]
