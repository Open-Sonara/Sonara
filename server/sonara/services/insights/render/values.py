"""Numbers as people read them, the same in charts, cards and PDF files: ``1,284 plays``, ``12 h 5 min``, ``3.4 GB``. What
isn't known is said in words, never as 0."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Sequence

__all__ = ["UNKNOWN", "change_text", "format_value", "listening", "plural", "ticks"]

UNKNOWN = "not recorded"
_BYTES = ("B", "KB", "MB", "GB", "TB", "PB")
_UNITS = {"bpm": "BPM", "lufs": "LUFS", "lu": "LU", "db": "dB", "kbps": "kbps", "hz": "Hz", "days": "days",
          "years": "years"}  # fmt: skip
_MONEY = re.compile(r"[A-Z]{3}")
_MINUTE, _HOUR, _DAY = 60_000, 3_600_000, 86_400_000


def plural(n: float, one: str, many: str | None = None) -> str:
    """``1 play``, ``1,204 plays``."""
    return f"{_number(n)} {one if n == 1 else many or one + 's'}"


def _number(value: float, digits: int | None = None) -> str:
    """Grouped, without a decimal part nobody needs."""
    if digits is None:
        digits = 0 if abs(value) >= 100 or float(value).is_integer() else 1 if abs(value) >= 10 else 2
    text = f"{abs(value):,.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"\u2212{text}" if value < 0 and text != "0" else text


def listening(ms: float) -> str:
    """Listening time as the website writes it: ``45 min``, ``12 h 5 min``, ``3 days 4 h``; under a minute in seconds."""
    if 0 < ms < _MINUTE:
        return f"{int(ms // 1000)} s"
    minutes = int(max(0, ms) // _MINUTE)
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    if hours < 48:
        return f"{hours:,} h {rest} min" if rest else f"{hours:,} h"
    days, hours = divmod(hours, 24)
    return f"{days:,} days {hours} h" if hours else f"{days:,} days"


def _short(value: float) -> str:
    """For an axis or a narrow place: ``12.9K``, ``4.2M``."""
    for size, letter in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= size * (10 if letter == "K" else 1):
            return _number(value / size, 1 if abs(value) < size * 100 else 0) + letter
    return _number(value)


def format_value(value: float | None, unit: str = "", *, short: bool = False) -> str:
    """``unit``: ``""`` or ``count`` (a plain number), ``ms`` (listening time), ``bytes``, ``percent`` (0 to 100), ``share``
    (0 to 1), a currency code (``EUR``), one of BPM, LUFS, dB, kbps, Hz, days, years, or a word put after the number."""
    if value is None or not math.isfinite(value):
        return "\u2013" if short else UNKNOWN
    if unit == "ms":
        if not short:
            return listening(value)
        if value >= _HOUR or value == 0:
            return f"{_number(value / _HOUR, 0 if value >= 10 * _HOUR else 1)} h"
        return f"{_number(value / _MINUTE, 0)} min" if value >= _MINUTE else f"{_number(value / 1000, 0)} s"
    if unit == "bytes":
        size, at = float(max(0.0, value)), 0
        while size >= 1024 and at < len(_BYTES) - 1:
            size, at = size / 1024, at + 1
        return f"{_number(size, 0 if at == 0 or size >= 100 else 1)} {_BYTES[at]}"
    if unit in ("percent", "share"):
        part = value * 100 if unit == "share" else value
        return f"{'<' if 0 < part < 0.1 else ''}{_number(max(part, 0.1) if 0 < part < 0.1 else part, 0 if abs(part) >= 10 else 1)}%"
    if _MONEY.fullmatch(unit):
        return f"{chr(0x2212) if value < 0 else ''}{abs(value):,.2f} {unit}"
    number = _short(value) if short else _number(value)
    if unit in ("", "count"):
        return number
    return f"{number} {_UNITS.get(unit.lower(), unit)}"


def change_text(value: float | None, previous: float | None, unit: str = "", compared: str = "") -> str:
    """What changed since an earlier period: ``+34 (12%) from June``. No percentage when there was nothing before."""
    if value is None or previous is None:
        return ""
    since = f" from {compared}" if compared else ""
    difference = value - previous
    if difference == 0:
        return f"The same as {compared}" if compared else "No change"
    if previous == 0:
        return f"New since {compared}" if compared else "New"
    sign = "+" if difference > 0 else "\u2212"
    shown = format_value(abs(difference), unit, short=unit in ("", "count") and abs(difference) >= 100_000)
    if unit in ("percent", "share"):  # a difference of two percentages is in points
        points = abs(difference) * (100 if unit == "share" else 1)
        return f"{sign}{_number(points, 1)} points{since}"
    return f"{sign}{shown} ({format_value(abs(difference / previous) * 100, 'percent')}){since}"


_TIME_STEPS = (1000, 2000, 5000, 10_000, 15_000, 30_000, _MINUTE, 2 * _MINUTE, 5 * _MINUTE, 10 * _MINUTE, 15 * _MINUTE,
               30 * _MINUTE, _HOUR, 2 * _HOUR, 3 * _HOUR, 5 * _HOUR, 10 * _HOUR)  # fmt: skip


def ticks(low: float, high: float, unit: str = "", most: int = 5) -> list[float]:
    """Round numbers along an axis, from 0 (or below ``low``) to the first one at or above ``high``."""
    low, high = min(low, 0.0), max(high, 0.0)
    if high <= low:
        high = low + (1000.0 if unit == "ms" else 1.0)
    step = next(_steps(low, high, unit, (high - low) / most))
    first, last = math.floor(low / step + 1e-9), math.ceil(high / step - 1e-9)
    while last - first > most:
        step = next(_steps(low, high, unit, step * 1.01))
        first, last = math.floor(low / step + 1e-9), math.ceil(high / step - 1e-9)
    return [n * step for n in range(first, max(last, first + 1) + 1)]


def _steps(low: float, high: float, unit: str, least: float) -> Iterator[float]:
    """Round distances between two marks, from ``least`` up."""
    if unit == "ms":
        yield from (float(s) for s in _TIME_STEPS if s >= least)
        for step in _steps(low, high, "", least / _HOUR):
            yield step * _HOUR
        return
    if unit == "bytes":
        size = 1.0
        while True:
            yield from (n * size for n in (1, 2, 5, 10, 20, 50, 100, 200, 500) if n * size >= least)
            size *= 1024
    whole = unit not in ("percent", "share") and float(low).is_integer() and float(high).is_integer()
    power = 10.0 ** math.floor(math.log10(least))
    while True:
        for n in (1.0, 2.0, 2.5, 5.0):
            step = n * power
            if step >= least * (1 - 1e-9) and (not whole or (step >= 1 and step.is_integer())):
                yield step
        power *= 10


def is_word(unit: str) -> bool:
    """Whether the unit is a word after the number ("plays"), which needn't be said with every one."""
    return (
        bool(unit) and unit not in ("count", "ms", "bytes", "percent", "share") and not _MONEY.fullmatch(unit)
    )


def bare(unit: str) -> str:
    """The unit for numbers beside which the word stands already."""
    return "" if is_word(unit) else unit


def share(value: float, whole: float) -> str:
    return format_value(value / whole * 100, "percent") if whole > 0 else ""


def total(values: Sequence[float | None]) -> float:
    return sum(v for v in values if v is not None)
