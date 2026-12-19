"""Numbers as people read them, the same in charts, cards and PDF files: ``1,284 plays``, ``12 h 5 min``, ``3.4 GB``. What
isn't known is said in words, never as 0."""

from __future__ import annotations

import calendar
import math
import re
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta

__all__ = [
    "UNKNOWN",
    "bare",
    "caption",
    "change_text",
    "format_value",
    "listening",
    "one_of",
    "plural",
    "ticks",
    "under",
]

UNKNOWN = "not recorded"
_BYTES = ("B", "KB", "MB", "GB", "TB", "PB")
_UNITS = {"bpm": "BPM", "lufs": "LUFS", "lu": "LU", "db": "dB", "kbps": "kbps", "khz": "kHz", "hz": "Hz",
          "latency_ms": "ms"}  # fmt: skip
_OF = {"score": 100, "rating": 5}
_PLAIN = frozenset({"", "count", "ratio", "number", "text", "year"})
_SIGNS = frozenset(
    {*_PLAIN, *_UNITS, *_OF, "ms", "bytes", "bytes_per_second", "percent", "share", "points", "money", "date"}
)
_POINTS = ("percent", "share", "score", "rating", "points")  # what changes by points, not by percent
#: Numbers of work and waiting, which the engine has in ``ms`` like listening time: there a second matters. The website's list
#: (``lib/insights/chart/units.ts``, ``WAITS``) is the same one.
WAITS = frozenset(
    {"average_time", "longest_time", "step_time", "transcode_time", "task_time", "start_time", "stall_time"}
)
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


def _waiting(ms: float) -> str:
    """``806 ms``, ``1.4 s``, ``45 s``, ``3 min``."""
    if ms >= 2 * _MINUTE:
        return listening(ms)
    return (
        f"{_number(ms / 1000, 1 if ms < 10_000 else 0)} s"
        if ms >= 1000
        else f"{_number(ms, 1 if ms < 10 else 0)} ms"
    )


def _percent(part: float) -> str:
    """Never ``0%`` for something, nor ``100%`` while anything is missing."""
    if 0 < part < 0.1:
        return "<0.1%"
    if 99.9 < part < 100:
        return ">99.9%"
    return f"{_number(part, 1 if abs(part) < 10 or 99 < part < 100 else 0)}%"


def _short(value: float) -> str:
    """For an axis or a narrow place: ``12.9K``, ``4.2M``."""
    for size, letter in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= size * (10 if letter == "K" else 1):
            return _number(value / size, 1 if abs(value) < size * 100 else 0) + letter
    return _number(value)


def format_value(value: float | None, unit: str = "", *, short: bool = False) -> str:
    """``unit``: one of the query engine's (``registry.UNITS``: ``count``, ``ms`` for listening time, ``percent``, ``ratio``,
    ``score``, ``days``, ``date`` in milliseconds, ``bytes``, ``bytes_per_second``, ``money``, ``bpm``, ``lufs``, ``hz``,
    ``kbps``, ``rating``, ``text``), ``share`` (0 to 1), ``points``, a currency code (``EUR``), ``""`` for a plain number, or
    a word for what is counted (``plays``)."""
    if value is None or not math.isfinite(value):
        return "\u2013" if short else UNKNOWN
    if unit == "ms":
        if not short:
            return listening(value)
        if value >= _HOUR or value == 0:
            return f"{_number(value / _HOUR, 0 if value >= 10 * _HOUR else 1)} h"
        return f"{_number(value / _MINUTE, 0)} min" if value >= _MINUTE else f"{_number(value / 1000, 0)} s"
    if unit in ("bytes", "bytes_per_second"):
        size, at = float(max(0.0, value)), 0
        while size >= 1024 and at < len(_BYTES) - 1:
            size, at = size / 1024, at + 1
        speed = "/s" if unit == "bytes_per_second" else ""
        return f"{_number(size, 0 if at == 0 or size >= 100 else 1)} {_BYTES[at]}{speed}"
    if unit in ("percent", "share"):
        return _percent(value * 100 if unit == "share" else value)
    if unit == "latency_ms":
        return _waiting(value)
    if unit == "money" or _MONEY.fullmatch(unit):  # without a code the amount still isn't a plain number
        small = 0 < value < 0.005
        amount = "<0.01" if small else f"{chr(0x2212) if value < 0 else ''}{abs(value):,.2f}"
        return amount if unit == "money" else f"{amount} {unit}"
    if unit == "date":
        return _date(value)
    if unit == "year":
        return str(round(value))
    if unit == "hz" and abs(value) >= 1000:
        return f"{_number(value / 1000, 1)} kHz"
    number = _short(value) if short else _number(value, 1 if unit in _OF else None)
    if unit in _PLAIN or (short and unit in _OF):
        return number
    if unit in _OF:
        return f"{number} of {_OF[unit]}"
    return f"{number} {_UNITS.get(unit.lower()) or (one_of(unit) if value == 1 else unit)}"


def _date(value: float) -> str:
    """A moment in milliseconds as a day: ``5 Sep 2026``."""
    try:
        day = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=value)
    except OverflowError:
        return UNKNOWN
    return f"{day.day} {calendar.month_abbr[day.month]} {day.year}"


def one_of(word: str) -> str:
    """What one of them is called: ``plays`` → ``play``."""
    if word == "people":
        return "person"
    return word[:-3] + "y" if word.endswith("ies") else word[:-1] if word.endswith("s") else word


def change_text(value: float | None, previous: float | None, unit: str = "", compared: str = "", *,
                percent: bool = True) -> str:  # fmt: skip
    """What changed since an earlier period: ``+34 (12%) from June``. No percentage when there was nothing before, for
    shares and scores (their change is in points), and where ``percent`` is off: there's too little to take one of."""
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
    if unit == "date":
        return ""
    if unit in _POINTS:
        points = round(abs(difference) * (100 if unit == "share" else 1), 1)
        return f"{sign}{_number(points, 1)} {'point' if points == 1 else 'points'}{since}"
    part = f" ({format_value(abs(difference / previous) * 100, 'percent')})" if percent else ""
    return f"{sign}{shown}{part}{since}"


_TIME_STEPS = (1000, 2000, 5000, 10_000, 15_000, 30_000, _MINUTE, 2 * _MINUTE, 5 * _MINUTE, 10 * _MINUTE, 15 * _MINUTE,
               30 * _MINUTE, _HOUR, 2 * _HOUR, 3 * _HOUR, 5 * _HOUR, 10 * _HOUR)  # fmt: skip


def level(unit: str) -> bool:
    """Whether 0 of it means nothing (tempo, loudness, years), so that a line of it needn't start there."""
    return unit.lower() in ("bpm", "lufs", "db", "hz", "khz", "rating", "year", "date")


def ticks(low: float, high: float, unit: str = "", most: int = 5, *, zero: bool = True) -> list[float]:
    """Round numbers along an axis, from 0 (or below ``low``) to the first one at or above ``high``. ``zero`` off: only
    around the values."""
    if zero:
        low, high = min(low, 0.0), max(high, 0.0)
    elif high - low < abs(high) * 0.02:
        low, high = low - max(1.0, abs(high) * 0.02), high + max(1.0, abs(high) * 0.02)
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
    if unit in ("bytes", "bytes_per_second"):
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


def caption(unit: str) -> str:
    """The unit as a word that can stand once beside many numbers (``plays``, ``BPM``); "" when it belongs to each."""
    if unit.lower() in _UNITS and unit.lower() not in (
        "hz",
        "latency_ms",
    ):  # (these are written in two units)
        return _UNITS[unit.lower()]
    return "" if unit.lower() in _SIGNS or _MONEY.fullmatch(unit) else unit


def bare(unit: str) -> str:
    """The unit for numbers beside which its word stands already."""
    return "" if caption(unit) else unit


def under(heading: str, unit: str) -> str:
    """The unit for numbers under a heading: none when it says what is counted ("Plays")."""
    return "" if unit.lower() not in _SIGNS and unit.lower() in heading.lower() else unit


def share(value: float, whole: float) -> str:
    return format_value(value / whole * 100, "percent") if whole > 0 else ""


def total(values: Sequence[float | None]) -> float:
    return sum(v for v in values if v is not None)
