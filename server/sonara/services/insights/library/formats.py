"""What can be said about an audio file, in ids and names: codec, container, sampling, bitrate and size in steps.

The quality page and the query engine's datasets group by the same expressions, so their rows carry the same ids and a
filter made from one works in the other. An id of None is "not known": a header that says nothing, never 0.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import String, case, cast

__all__ = ["BITRATES", "FORMATS", "SIZES", "Format", "name"]

_KIB, _MIB = 1024, 1024 * 1024
_MARK = {"opus": "Opus", "vorbis": "Vorbis", "wavpack": "WavPack", "musepack": "Musepack", "matroska": "Matroska",
         "ogg": "Ogg", "webm": "WebM", "pcm": "PCM"}  # fmt: skip
CHANNELS = {"1": "Mono", "2": "Stereo", "6": "5.1", "8": "7.1"}


def _steps(*edges: tuple[float, str, str]) -> tuple[tuple[float, str, str], ...]:
    return edges


# (from this value on, id, name): the step a value falls in is the last one it reaches
BITRATES = _steps((0, "under_96", "Under 96 kbps"), (96, "96_127", "96 to 127 kbps"), (128, "128_191", "128 to 191 kbps"),
                  (192, "192_255", "192 to 255 kbps"), (256, "256_319", "256 to 319 kbps"),
                  (320, "320_499", "320 to 499 kbps"), (500, "500_999", "500 to 999 kbps"),
                  (1000, "1000_1999", "1,000 to 1,999 kbps"), (2000, "2000_up", "2,000 kbps and more"))  # fmt: skip
SIZES = _steps((0, "under_2", "Under 2 MB"), (2 * _MIB, "2_5", "2 to 5 MB"), (5 * _MIB, "5_10", "5 to 10 MB"),
               (10 * _MIB, "10_25", "10 to 25 MB"), (25 * _MIB, "25_50", "25 to 50 MB"),
               (50 * _MIB, "50_100", "50 to 100 MB"), (100 * _MIB, "100_250", "100 to 250 MB"),
               (250 * _MIB, "250_up", "250 MB and more"))  # fmt: skip


def _step(steps: tuple[tuple[float, str, str], ...]) -> Callable[[Any], Any]:
    def expression(column: Any) -> Any:
        return case(*((column >= edge, key) for edge, key, _ in reversed(steps)))

    return expression


def _text(column: Any) -> Any:
    return cast(column, String)


def _yes_no(column: Any) -> Any:
    return case((column.is_(True), "yes"), (column.is_(False), "no"))


def _mark(value: str) -> str:
    plain = value.split("_")[0].lower()
    return _MARK.get(plain) or value.replace("_", " ").upper()


def _hertz(value: str) -> str:
    return f"{int(value) / 1000:g} kHz"


@dataclass(frozen=True)
class Format:
    """A fact of a file: its column, how to group by it and what an id is called. ``values``: all ids, when it is in steps
    or has few."""

    key: str
    label: str
    column: str
    expression: Callable[[Any], Any]
    naming: Callable[[str], str]
    values: tuple[tuple[str, str], ...] = ()
    steps: bool = False

    def sql(self, file: Any) -> Any:
        """The id, from ``audio_files`` (the class, an alias or the table's columns)."""
        return self.expression(getattr(file, self.column))


def _named(steps: tuple[tuple[float, str, str], ...]) -> dict[str, Any]:
    names = {key: label for _, key, label in steps}
    return {
        "expression": _step(steps),
        "naming": lambda i: names.get(i, i),
        "values": tuple(names.items()),
        "steps": True,
    }


_LOSSLESS = {"yes": "Lossless format", "no": "Lossy format"}
FORMATS: dict[str, Format] = {f.key: f for f in (
    Format("codec", "Codec", "codec", lambda c: c, _mark),
    Format("container", "File type", "container", lambda c: c, _mark),
    Format("lossless", "Lossless or lossy", "lossless", _yes_no, lambda i: _LOSSLESS.get(i, i), tuple(_LOSSLESS.items())),
    Format("bitrate", "Bitrate", "bitrate_kbps", **_named(BITRATES)),
    Format("sample_rate", "Sample rate", "sample_rate_hz", _text, _hertz),
    Format("bit_depth", "Bit depth", "bit_depth", _text, lambda i: f"{i}-bit"),
    Format("channels", "Channels", "channels", _text, lambda i: CHANNELS.get(i, f"{i} channels")),
    Format("size", "File size", "size_bytes", **_named(SIZES)),
)}  # fmt: skip


def name(key: str, value: str | None) -> str:
    """What an id of a fact is called ("flac" is "FLAC", "96000" is "96 kHz"); None is "Not known"."""
    if value is None:
        return "Not known"
    return "Other" if value == "other" else FORMATS[key].naming(value)
