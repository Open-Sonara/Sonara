"""Read embedded tags and technical properties from audio files with Mutagen.

Normalizes the three major tag families (ID3, Vorbis comments, MP4 atoms) into one structure.
FFprobe is used as a fallback for technical properties of formats Mutagen cannot parse.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

import mutagen
from mutagen.flac import Picture
from mutagen.id3 import ID3, TALB, TIT2, TPE1, TPE2, TRCK, WOAR
from mutagen.mp4 import MP4Tags

from sonara.services.library.text import clean, split_artists

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = frozenset(
    {".mp3", ".flac", ".m4a", ".m4b", ".mp4", ".aac", ".alac", ".opus", ".ogg", ".oga",
     ".wav", ".aif", ".aiff", ".wma", ".ape", ".wv", ".mpc", ".dsf"}
)  # fmt: skip
LOSSLESS_CODECS = frozenset(
    {"flac", "alac", "pcm", "ape", "wavpack", "dsd", "wma_lossless", "tta", "tak", "truehd", "mlp"}
)
# Phase 36: audio formats Sonara recognizes but doesn't catalogue (not in SUPPORTED_EXTENSIONS): scans count them so
# Sonara Quality's Audio Health can report them. Reported only; never touched.
UNSUPPORTED_AUDIO_EXTENSIONS = frozenset(
    {".dff", ".tak", ".tta", ".mka", ".caf", ".w64", ".ac3", ".eac3", ".dts", ".amr", ".au", ".ra", ".rm", ".shn",
     ".ofr", ".spx", ".mp2", ".m4p", ".aa", ".aax", ".mid", ".midi", ".weba"}
)  # fmt: skip
_MAX_RAW_KEYS = 200
_MAX_RAW_VALUE = 1000
_MAX_PICTURE_BYTES = 20 * 1024 * 1024
_YEAR = re.compile(r"(1[0-9]{3}|2[0-9]{3})")
_DATE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?")


class UnreadableAudio(Exception):
    """The file is not a supported or readable audio file."""


class AudioUnavailable(OSError):
    """The file couldn't be read right now: the operating system refused or failed the read (a NAS that stopped
    answering, a permission change, a mount that went away). Not a sign that the file is bad, so callers never mark
    it unreadable or corrupt for this (Phase 36, QM6). Mutagen's own "not enough data" (a truncated file) stays
    :class:`UnreadableAudio`."""


def _environment_error(exc: BaseException) -> OSError | None:
    """The OSError with an errno behind ``exc`` (Mutagen wraps them in ``MutagenError``), or None. A bare ``IOError``
    without one is how Mutagen reports a short read, which is the file's problem."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, OSError) and (current.errno is not None or getattr(current, "winerror", None)):
            return current
        nested = current.args[0] if current.args and isinstance(current.args[0], BaseException) else None
        current = current.__cause__ or current.__context__ or nested
    return None


def _unreadable(exc: BaseException) -> Exception:
    """What a failed Mutagen open means: :class:`AudioUnavailable` for a storage problem, else
    :class:`UnreadableAudio`."""
    environment = _environment_error(exc)
    if environment is not None:
        return AudioUnavailable(environment.errno, environment.strerror or str(environment))
    return UnreadableAudio(f"{type(exc).__name__}: {exc}")


@dataclass(slots=True)
class EmbeddedPicture:
    data: bytes
    mime: str


@dataclass(slots=True)
class AudioMetadata:
    # Descriptive
    title: str | None = None
    artists: list[str] = field(default_factory=list)
    album_artists: list[str] = field(default_factory=list)
    album: str | None = None
    track_number: int | None = None
    track_total: int | None = None
    disc_number: int | None = None
    disc_total: int | None = None
    year: int | None = None
    date: str | None = None  # ISO yyyy[-mm[-dd]]
    original_year: int | None = None
    genres: list[str] = field(default_factory=list)
    moods: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    isrc: str | None = None
    composer: str | None = None
    label: str | None = None
    compilation: bool = False
    # MusicBrainz release types ("album", "single", "ep", "soundtrack", "compilation", "live"…), lower-case
    release_types: list[str] = field(default_factory=list)
    explicit: bool | None = None
    has_lyrics: bool = False
    lyrics: str | None = None  # plain text
    synced_lyrics: str | None = None  # LRC
    mb_recording_id: str | None = None
    mb_release_id: str | None = None
    mb_release_group_id: str | None = None
    mb_artist_ids: list[str] = field(default_factory=list)
    replaygain_track_db: float | None = None
    replaygain_album_db: float | None = None
    replaygain_track_peak: float | None = None
    # Technical
    duration_ms: int | None = None
    codec: str = "unknown"
    container: str = "unknown"
    bitrate_kbps: int | None = None
    sample_rate_hz: int | None = None
    bit_depth: int | None = None
    channels: int | None = None
    picture: EmbeddedPicture | None = None
    raw: dict[str, list[str]] = field(default_factory=dict)
    # Phase 31: the text of the ``.lrc`` sidecar when the caller already read it (remote scans read it from the
    # bucket listing); None means "look next to the file" as before.
    sidecar_lrc: str | None = None
    # Phase 36 technical extras (None: not known; the FFprobe fallback fills what it reports, Sonara Quality's probe
    # the rest): codec profile ("lc", "he_aac" …), bitrate mode (cbr/vbr/abr/unknown), encoder, channel layout
    codec_profile: str | None = None
    bitrate_mode: str | None = None
    encoder: str | None = None
    channel_layout: str | None = None

    @property
    def lossless(self) -> bool:
        return self.codec in LOSSLESS_CODECS

    @property
    def lossless_basis(self) -> str | None:
        """What :attr:`lossless` rests on: the codec name ("codec"), or None when the codec isn't known."""
        return None if self.codec == "unknown" else "codec"


# --- small parsers ---------------------------------------------------------------------------------


def _int(value: object, upper: int = 9999) -> int | None:
    try:
        number = int(str(value).strip().split("/")[0])
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= upper else None


def _pair(value: object) -> tuple[int | None, int | None]:
    """'3/12' -> (3, 12); (3, 12) -> (3, 12)."""
    if isinstance(value, tuple | list) and len(value) == 2:
        return _int(value[0]), _int(value[1])
    text = str(value or "")
    if "/" in text:
        a, b = text.split("/", 1)
        return _int(a), _int(b)
    return _int(text), None


def _date(value: object) -> tuple[str | None, int | None]:
    text = str(value or "").strip()
    match = _DATE.match(text)
    if match:
        year = int(match.group(1))
        if not 1000 <= year <= 2999:
            return None, None
        iso = (
            match.group(1)
            + (f"-{match.group(2)}" if match.group(2) else "")
            + (f"-{match.group(3)}" if match.group(3) else "")
        )
        return iso, year
    found = _YEAR.search(text)
    return (found.group(1), int(found.group(1))) if found else (None, None)


def _gain(value: object) -> float | None:
    try:
        number = float(str(value).lower().replace("db", "").strip())
    except (TypeError, ValueError):
        return None
    return number if -60.0 <= number <= 60.0 else None


def _bool(value: object) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes"}


def _advisory(value: object) -> bool | None:
    """iTunes advisory / MP4 rtng: 1 or 4 = explicit, 2 = clean, 0 = none."""
    text = str(value).strip()
    if text in {"1", "4"}:
        return True
    if text == "2":
        return False
    return None


def _release_types(values: list[str]) -> list[str]:
    """'album; soundtrack', 'Album/Live' or several values -> ['album', 'soundtrack']."""
    out: list[str] = []
    for value in values:
        for part in re.split(r"[;/,]", value):
            name = " ".join(part.split()).lower()
            if name and len(name) <= 40 and name not in out:
                out.append(name)
    return out[:8]


def _strings(values: object) -> list[str]:
    if values is None:
        return []
    items = values if isinstance(values, list | tuple) else [values]
    result = []
    for item in items:
        text = clean(item.decode("utf-8", "replace") if isinstance(item, bytes) else item)
        if text:
            result.append(text)
    return result


def _first(values: object) -> str | None:
    items = _strings(values)
    return items[0] if items else None


def _long(values: object) -> str | None:
    """The first value as long text (lyrics), not cut to the usual tag length."""
    items = values if isinstance(values, list | tuple) else [values]
    for item in items:
        if item is None:
            continue
        text = clean(item.decode("utf-8", "replace") if isinstance(item, bytes) else item, 100_000)
        if text:
            return text
    return None


# --- tag families --------------------------------------------------------------------------------------


def _from_vorbis(tags: Any, meta: AudioMetadata) -> None:
    get = {k.lower(): v for k, v in tags.items()} if hasattr(tags, "items") else {}

    def first(*keys: str) -> str | None:
        for key in keys:
            if key in get and _strings(get[key]):
                return _first(get[key])
        return None

    def many(*keys: str) -> list[str]:
        for key in keys:
            if key in get and _strings(get[key]):
                return _strings(get[key])
        return []

    meta.title = first("title")
    meta.artists = many("artists") or [a for v in many("artist") for a in split_artists(v)]
    meta.album_artists = many("albumartists") or [
        a for v in many("albumartist", "album artist") for a in split_artists(v)
    ]
    meta.album = first("album")
    meta.track_number, meta.track_total = _pair(first("tracknumber"))
    meta.track_total = meta.track_total or _int(first("tracktotal", "totaltracks"))
    meta.disc_number, meta.disc_total = _pair(first("discnumber"))
    meta.disc_total = meta.disc_total or _int(first("disctotal", "totaldiscs"))
    meta.date, meta.year = _date(first("date", "year"))
    _, meta.original_year = _date(first("originaldate", "originalyear"))
    meta.genres = many("genre")
    meta.moods = many("mood")
    meta.languages = many("language")
    meta.isrc = first("isrc")
    meta.composer = first("composer")
    meta.label = first("label", "organization", "publisher")
    meta.compilation = _bool(first("compilation") or "")
    meta.release_types = _release_types(many("releasetype", "musicbrainz_albumtype"))
    meta.explicit = _advisory(first("itunesadvisory", "explicit") or "")
    meta.lyrics = _long(get.get("lyrics")) or _long(get.get("unsyncedlyrics"))
    meta.synced_lyrics = _long(get.get("syncedlyrics"))
    meta.has_lyrics = bool(meta.lyrics or meta.synced_lyrics)
    meta.mb_recording_id = first("musicbrainz_trackid")
    meta.mb_release_id = first("musicbrainz_albumid")
    meta.mb_release_group_id = first("musicbrainz_releasegroupid")
    meta.mb_artist_ids = many("musicbrainz_artistid")
    meta.replaygain_track_db = _gain(first("replaygain_track_gain"))
    meta.replaygain_album_db = _gain(first("replaygain_album_gain"))
    meta.replaygain_track_peak = _gain(first("replaygain_track_peak"))


def _from_id3(tags: Any, meta: AudioMetadata) -> None:
    def text(frame_id: str) -> list[str]:
        frame = tags.get(frame_id)
        return _strings(getattr(frame, "text", None)) if frame is not None else []

    def txxx(desc: str) -> list[str]:
        for frame in tags.getall("TXXX"):
            if str(frame.desc).lower() == desc.lower():
                return _strings(frame.text)
        return []

    meta.title = _first(text("TIT2"))
    meta.artists = txxx("ARTISTS") or [a for v in text("TPE1") for a in split_artists(v)]
    meta.album_artists = [a for v in text("TPE2") for a in split_artists(v)]
    meta.album = _first(text("TALB"))
    meta.track_number, meta.track_total = _pair(_first(text("TRCK")))
    meta.disc_number, meta.disc_total = _pair(_first(text("TPOS")))
    meta.date, meta.year = _date(_first(text("TDRC")) or _first(text("TYER")))
    _, meta.original_year = _date(_first(text("TDOR")))
    tcon = tags.get("TCON")
    meta.genres = _strings(getattr(tcon, "genres", None)) if tcon is not None else []
    meta.moods = text("TMOO") or txxx("MOOD")
    meta.languages = text("TLAN") or txxx("LANGUAGE")
    meta.isrc = _first(text("TSRC"))
    meta.composer = _first(text("TCOM"))
    meta.label = _first(text("TPUB"))
    meta.compilation = _bool(_first(text("TCMP")) or "")
    meta.release_types = _release_types(txxx("MusicBrainz Album Type") or txxx("RELEASETYPE"))
    meta.explicit = _advisory(_first(txxx("ITUNESADVISORY")) or "")
    uslt = tags.getall("USLT")
    meta.lyrics = clean(str(uslt[0].text), 100_000) if uslt else None
    sylt = tags.getall("SYLT")
    if sylt and getattr(sylt[0], "format", 2) == 2:  # timestamps in milliseconds
        lines = [
            f"[{ms // 60000:02d}:{ms % 60000 / 1000:05.2f}]{' '.join(str(text).split())}"
            for text, ms in sylt[0].text
            if str(text).strip()
        ]
        meta.synced_lyrics = "\n".join(lines) or None
    meta.has_lyrics = bool(meta.lyrics or meta.synced_lyrics)
    for ufid in tags.getall("UFID"):
        if getattr(ufid, "owner", "") == "http://musicbrainz.org":
            meta.mb_recording_id = clean(ufid.data.decode("ascii", "ignore"))
    meta.mb_recording_id = meta.mb_recording_id or _first(txxx("MusicBrainz Release Track Id"))
    meta.mb_release_id = _first(txxx("MusicBrainz Album Id"))
    meta.mb_release_group_id = _first(txxx("MusicBrainz Release Group Id"))
    meta.mb_artist_ids = txxx("MusicBrainz Artist Id")
    meta.replaygain_track_db = _gain(_first(txxx("REPLAYGAIN_TRACK_GAIN")))
    meta.replaygain_album_db = _gain(_first(txxx("REPLAYGAIN_ALBUM_GAIN")))
    meta.replaygain_track_peak = _gain(_first(txxx("REPLAYGAIN_TRACK_PEAK")))
    pictures = tags.getall("APIC")
    if pictures:
        front = next((p for p in pictures if getattr(p, "type", None) == 3), pictures[0])
        if front.data and len(front.data) <= _MAX_PICTURE_BYTES:
            meta.picture = EmbeddedPicture(bytes(front.data), str(front.mime or "image/jpeg"))


def _from_mp4(tags: Any, meta: AudioMetadata) -> None:
    def free(name: str) -> list[str]:
        return _strings(tags.get(f"----:com.apple.iTunes:{name}"))

    meta.title = _first(tags.get("\xa9nam"))
    meta.artists = free("ARTISTS") or [a for v in _strings(tags.get("\xa9ART")) for a in split_artists(v)]
    meta.album_artists = [a for v in _strings(tags.get("aART")) for a in split_artists(v)]
    meta.album = _first(tags.get("\xa9alb"))
    trkn = tags.get("trkn")
    if trkn:
        meta.track_number, meta.track_total = _pair(trkn[0])
    disk = tags.get("disk")
    if disk:
        meta.disc_number, meta.disc_total = _pair(disk[0])
    meta.date, meta.year = _date(_first(tags.get("\xa9day")))
    meta.genres = _strings(tags.get("\xa9gen"))
    meta.moods = free("MOOD")
    meta.languages = free("LANGUAGE")
    meta.isrc = _first(free("ISRC"))
    meta.composer = _first(tags.get("\xa9wrt"))
    meta.label = _first(free("LABEL"))
    meta.compilation = bool(tags.get("cpil"))
    meta.release_types = _release_types(free("MusicBrainz Album Type") or free("RELEASETYPE"))
    rtng = tags.get("rtng")
    meta.explicit = _advisory(rtng[0]) if rtng else None
    meta.lyrics = _long(tags.get("\xa9lyr"))
    meta.has_lyrics = bool(meta.lyrics)
    meta.mb_recording_id = _first(free("MusicBrainz Track Id"))
    meta.mb_release_id = _first(free("MusicBrainz Album Id"))
    meta.mb_release_group_id = _first(free("MusicBrainz Release Group Id"))
    meta.mb_artist_ids = free("MusicBrainz Artist Id")
    meta.replaygain_track_db = _gain(_first(free("replaygain_track_gain")))
    meta.replaygain_album_db = _gain(_first(free("replaygain_album_gain")))
    covers = tags.get("covr")
    if covers:
        cover = covers[0]
        mime = "image/png" if getattr(cover, "imageformat", 13) == 14 else "image/jpeg"
        if len(cover) <= _MAX_PICTURE_BYTES:
            meta.picture = EmbeddedPicture(bytes(cover), mime)


def _vorbis_pictures(audio: Any, meta: AudioMetadata) -> None:
    pictures = list(getattr(audio, "pictures", []) or [])
    if not pictures and audio.tags is not None:
        for encoded in audio.tags.get("metadata_block_picture", []):
            try:
                pictures.append(Picture(base64.b64decode(encoded)))  # type: ignore[no-untyped-call]
            except (ValueError, TypeError, mutagen.MutagenError):
                continue
    if pictures:
        front = next((p for p in pictures if p.type == 3), pictures[0])
        if front.data and len(front.data) <= _MAX_PICTURE_BYTES:
            meta.picture = EmbeddedPicture(bytes(front.data), front.mime or "image/jpeg")


def _raw_tags(tags: Any) -> dict[str, list[str]]:
    raw: dict[str, list[str]] = {}
    if tags is None or not hasattr(tags, "keys"):
        return raw
    for key in list(tags.keys())[:_MAX_RAW_KEYS]:
        name = str(key)
        if name.startswith(("APIC", "covr", "metadata_block_picture", "PRIV", "GEOB")):
            continue
        value = tags[key]
        values = getattr(value, "text", value)
        items = values if isinstance(values, list | tuple) else [values]
        strings = []
        for item in items:
            if isinstance(item, bytes | bytearray):
                continue
            text = str(item)
            if text:
                strings.append(text[:_MAX_RAW_VALUE])
        if strings:
            raw[name[:100]] = strings[:20]
    return raw


# --- technical properties ---------------------------------------------------------------------------------


def _codec(audio: Any) -> tuple[str, str]:
    kind = type(audio).__name__
    info = audio.info
    match kind:
        case "MP3" | "EasyMP3":
            return "mp3", "mp3"
        case "FLAC":
            return "flac", "flac"
        case "OggFLAC":
            return "flac", "ogg"
        case "OggOpus":
            return "opus", "ogg"
        case "OggVorbis":
            return "vorbis", "ogg"
        case "MP4" | "EasyMP4":
            codec = str(getattr(info, "codec", "") or "").lower()
            if codec.startswith("alac"):
                return "alac", "mp4"
            if codec.startswith("mp4a") or not codec:
                return "aac", "mp4"
            return codec, "mp4"
        case "AAC":
            return "aac", "adts"
        case "WAVE":
            return "pcm", "wav"
        case "AIFF":
            return "pcm", "aiff"
        case "ASF":
            name = str(getattr(info, "codec_name", "") or "").lower()
            return ("wma_lossless" if "lossless" in name else "wma"), "asf"
        case "MonkeysAudio":
            return "ape", "ape"
        case "WavPack":
            return "wavpack", "wavpack"
        case "Musepack":
            return "mpc", "mpc"
        case "DSF":
            return "dsd", "dsf"
    return kind.lower(), "unknown"


# FFprobe's codec names (``codec_name``) that differ from the names the Mutagen path uses (QM14). PCM variants are
# "pcm" (lossless) except the companded G.711 ones, which stay lossy under their own names.
_FFPROBE_CODECS = {
    "mp3float": "mp3", "mp3adu": "mp3", "mp3adufloat": "mp3", "aac_latm": "aac", "aac_fixed": "aac",
    "libfdk_aac": "aac", "libopus": "opus", "libvorbis": "vorbis", "wmalossless": "wma_lossless", "wmav1": "wma",
    "wmav2": "wma", "wmapro": "wma", "wmavoice": "wma", "musepack7": "mpc", "musepack8": "mpc",
}  # fmt: skip
_COMPANDED_PCM = frozenset({"pcm_alaw", "pcm_mulaw", "pcm_vidc"})
# FFprobe's container names (the first of ``format_name``) that differ from Mutagen's
_FFPROBE_CONTAINERS = {
    "mov": "mp4",
    "m4a": "mp4",
    "wv": "wavpack",
    "mpc8": "mpc",
    "aac": "adts",
    "webm": "matroska",
}
_PROFILE_JUNK = re.compile(r"[^a-z0-9]+")


def normalize_codec(name: str | None) -> str:
    """A codec name as Sonara stores it (``audio_files.codec``), whichever reader produced it: ``pcm_s24le`` ->
    ``pcm``, ``dsd_lsbf_planar`` -> ``dsd``, ``wmalossless`` -> ``wma_lossless``, ``mp3float`` -> ``mp3`` …; empty
    -> ``unknown``. Names Sonara already uses pass through unchanged."""
    value = (name or "").strip().lower()
    if not value:
        return "unknown"
    if value.startswith("pcm_"):
        return value if value in _COMPANDED_PCM else "pcm"
    if value.startswith("dsd_"):
        return "dsd"
    return _FFPROBE_CODECS.get(value, value)[:24]


def normalize_container(name: str | None) -> str:
    """A container name as Sonara stores it: FFprobe's ``mov`` -> ``mp4``, ``wv`` -> ``wavpack``, ``aac`` ->
    ``adts`` …; empty -> ``unknown``."""
    value = (name or "").strip().lower().split(",")[0]
    if not value:
        return "unknown"
    return _FFPROBE_CONTAINERS.get(value, value)[:24]


def normalize_profile(name: str | None) -> str | None:
    """A codec profile as Sonara stores it: lower case with underscores (FFprobe's ``HE-AACv2`` -> ``he_aacv2`` is
    spelled ``he_aac_v2``; ``LC`` -> ``lc``); None for nothing or FFprobe's "unknown"."""
    value = _PROFILE_JUNK.sub("_", (name or "").strip().lower()).strip("_")
    if not value or value == "unknown":
        return None
    return {"he_aacv2": "he_aac_v2"}.get(value, value)[:32]


def _ffprobe(path: Path | str, meta: AudioMetadata) -> bool:
    """Fill technical properties via FFprobe. Returns False if unavailable or failed.

    ``path`` may also be a temporary URL of a remote object (it is never logged)."""
    binary = shutil.which("ffprobe")
    if binary is None:
        return False
    try:
        result = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            [binary, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
             "-select_streams", "a:0", "--", str(path)],
            capture_output=True, timeout=30, check=False,
        )  # fmt: skip
        data = json.loads(result.stdout or b"{}")
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return False
    streams = data.get("streams") or []
    if not streams:
        return False
    stream, fmt = streams[0], data.get("format") or {}
    meta.codec = normalize_codec(str(stream.get("codec_name") or meta.codec))
    meta.container = normalize_container(str(fmt.get("format_name") or meta.container))
    meta.codec_profile = normalize_profile(stream.get("profile")) or meta.codec_profile
    layout = str(stream.get("channel_layout") or "").strip()
    meta.channel_layout = layout[:32] or meta.channel_layout
    duration = stream.get("duration") or fmt.get("duration")
    if duration:
        meta.duration_ms = int(float(duration) * 1000)
    bit_rate = stream.get("bit_rate") or fmt.get("bit_rate")
    if bit_rate:
        meta.bitrate_kbps = int(int(str(bit_rate)) / 1000)
    meta.sample_rate_hz = _int(stream.get("sample_rate"), 10_000_000)
    meta.channels = _int(stream.get("channels"), 64)
    meta.bit_depth = _int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample"), 64)
    return True


def ffprobe_into(source: Path | str, meta: AudioMetadata) -> bool:
    """FFprobe's technical properties of a file or a temporary URL into ``meta`` (False when it can't tell)."""
    return _ffprobe(source, meta)


def read_metadata(path: Path) -> AudioMetadata:
    """Read tags and technical properties. Raises :class:`UnreadableAudio` when the file isn't readable audio and
    :class:`AudioUnavailable` when the storage didn't answer (never a reason to mark the file unreadable)."""
    try:
        audio = mutagen.File(path)
    except (mutagen.MutagenError, OSError, ValueError, EOFError) as exc:
        raise _unreadable(exc) from exc
    return _metadata(audio, lambda meta: _ffprobe(path, meta), label=str(path))


def read_metadata_from(
    fileobj: BinaryIO, *, name: str, probe: Callable[[AudioMetadata], bool] | None = None
) -> AudioMetadata:
    """Read tags from a seekable file object (Phase 31: a remote object through a ``RangeReader``, so only the parts
    mutagen touches are downloaded). ``name`` is the file name (its extension helps guess the format); ``probe`` is
    the FFprobe fallback for when mutagen can't read the file (a temporary URL or a staged copy), or None."""
    try:
        audio = mutagen.File(fileobj)
    except (mutagen.MutagenError, OSError, ValueError, EOFError) as exc:
        raise _unreadable(exc) from exc
    return _metadata(audio, probe or (lambda meta: False), label=name)


def _metadata(audio: Any, probe: Callable[[AudioMetadata], bool], *, label: str) -> AudioMetadata:
    meta = AudioMetadata()
    if audio is None:
        if not probe(meta):
            raise UnreadableAudio("unrecognized audio format")
        return meta

    meta.codec, meta.container = _codec(audio)
    _mutagen_extras(audio, meta)
    info = audio.info
    length = getattr(info, "length", None)
    meta.duration_ms = int(length * 1000) if length else None
    bitrate = getattr(info, "bitrate", None)
    meta.bitrate_kbps = int(bitrate / 1000) if bitrate else None
    meta.sample_rate_hz = getattr(info, "sample_rate", None) or None
    meta.bit_depth = getattr(info, "bits_per_sample", None) or None
    meta.channels = getattr(info, "channels", None) or None

    tags = audio.tags
    try:
        if isinstance(tags, ID3):  # includes the ID3 variants embedded in WAV/AIFF files
            _from_id3(tags, meta)
        elif isinstance(tags, MP4Tags):
            _from_mp4(tags, meta)
        elif tags is not None:
            _from_vorbis(tags, meta)  # Vorbis comments, APEv2 and ASF behave like key -> values
        if type(audio).__name__ in {"FLAC", "OggVorbis", "OggOpus", "OggFLAC"}:
            _vorbis_pictures(audio, meta)
    except Exception:  # a malformed tag must not make the whole file unreadable
        logger.warning("could not parse tags", extra={"path": label}, exc_info=True)
    meta.raw = _raw_tags(tags)
    if not meta.duration_ms:
        probe(meta)
    return meta


def _mutagen_extras(audio: Any, meta: AudioMetadata) -> None:
    """Phase 36 (§52.3): the extras Mutagen already parsed (bitrate mode, encoder, AAC profile) for scans, with no
    extra file access; FFprobe's profile and layout, when it runs, come on top."""
    from sonara.services.quality.probe import mutagen_extras

    extras = mutagen_extras(audio)
    for name in ("bitrate_mode", "encoder", "codec_profile"):
        if extras.get(name) and getattr(meta, name) is None:
            setattr(meta, name, str(extras[name]))


_ID3_TEXT = {"title": TIT2, "artist": TPE1, "album": TALB, "albumartist": TPE2, "tracknumber": TRCK}
WRITABLE_TAGS = frozenset({*_ID3_TEXT, "website"})


def write_tags(path: Path, values: dict[str, str]) -> bool:
    """Write basic tags (``WRITABLE_TAGS``) in the file's own format; False when the format has no tags.

    mutagen's easy interface covers MP3, FLAC, Ogg, Opus and MP4. WAV and AIFF files carry ID3 tags without it
    (setting ``audio["title"]`` raises ``TypeError`` there), so their frames are written directly.
    """
    audio = mutagen.File(path, easy=True)
    if audio is None:
        return False
    if audio.tags is None:
        audio.add_tags()
    if isinstance(audio.tags, ID3):
        for key, value in values.items():
            if key == "website":
                audio.tags.setall("WOAR", [WOAR(url=value)])  # type: ignore[no-untyped-call]
            elif key in _ID3_TEXT:
                frame = _ID3_TEXT[key]
                audio.tags.setall(frame.__name__, [frame(encoding=3, text=[value])])  # type: ignore[no-untyped-call]
    else:
        for key, value in values.items():
            try:
                audio[key] = value
            except (
                KeyError,
                ValueError,
            ):  # a key this format's easy interface doesn't map (e.g. MP4 website)
                logger.debug("tag not supported", extra={"path": path.name, "tag": key})
    audio.save()
    return True
