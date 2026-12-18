"""Colors of charts, cards and PDF files.

The categorical colors are Sonara's own hues (orange first) in an order whose neighbors stay apart for color-blind
readers, with at least 3:1 against the background in both themes. They were chosen with a palette validator (OKLab
distances under simulated protanopia and deuteranopia): don't reorder or change one without checking again.
"""

from __future__ import annotations

import functools
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

__all__ = ["DARK", "LIGHT", "PRINT", "THEMES", "Theme", "apart", "contrast", "ink_on", "mix", "readable", "rgb",
           "series_from", "worst"]  # fmt: skip

_HEX = re.compile(r"#[0-9a-f]{6}")


@functools.lru_cache(maxsize=1024)
def rgb(color: str) -> tuple[int, int, int]:
    """``#rrggbb`` as numbers; ValueError for everything else, so no other text gets into a file."""
    lowered = color.lower()
    if not _HEX.fullmatch(lowered):
        raise ValueError(f"not a #rrggbb color: {color[:20]!r}")
    return int(lowered[1:3], 16), int(lowered[3:5], 16), int(lowered[5:7], 16)


def _hex(values: Iterable[float]) -> str:
    return "#" + "".join(f"{min(255, max(0, int(v + 0.5))):02x}" for v in values)


def mix(a: str, b: str, part: float) -> str:
    """``a`` with ``part`` (0 to 1) of ``b`` over it."""
    return _hex(x + (y - x) * part for x, y in zip(rgb(a), rgb(b), strict=True))


def _luminance(color: str) -> float:
    parts = [c / 255 for c in rgb(color)]
    r, g, b = [p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


@functools.lru_cache(maxsize=4096)
def contrast(a: str, b: str) -> float:
    """The contrast of two colors as WCAG measures it: 1 (none) to 21. Text needs 4.5, marks and large text 3."""
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def worst(color: str, backgrounds: Sequence[str]) -> float:
    return min(contrast(color, b) for b in backgrounds)


def readable(color: str, backgrounds: Sequence[str], least: float = 4.5) -> str:
    """The nearest shade of ``color`` with at least ``least`` contrast on every background: itself when it has it, else
    lighter or darker. On backgrounds where nothing has it (black beside white), black or white, whichever is better."""
    if worst(color, backgrounds) >= least:
        return color.lower()
    for step in range(1, 41):
        for end in sorted(("#ffffff", "#000000"), key=lambda e: -worst(e, backgrounds)):
            shade = mix(color, end, step / 40)
            if worst(shade, backgrounds) >= least:
                return shade
    return max(("#ffffff", "#000000"), key=lambda e: worst(e, backgrounds))


@functools.lru_cache(maxsize=4096)
def _lab(color: str) -> tuple[float, float, float]:
    """OKLab: numbers whose distance is how different two colors look."""
    r, g, b = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (v / 255 for v in rgb(color))
    )
    long = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    medium = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    short = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * long + 0.7936177850 * medium - 0.0040720468 * short,
            1.9779984951 * long - 2.4285922050 * medium + 0.4505937099 * short,
            0.0259040371 * long + 0.7827717662 * medium - 0.8086757660 * short)  # fmt: skip


def apart(a: str, b: str) -> float:
    """How different two colors look: below 15 they are easily mixed up."""
    return 100 * math.dist(_lab(a), _lab(b))


def series_from(accent: str, hues: Sequence[str], backgrounds: Sequence[str]) -> tuple[str, ...]:
    """Categorical colors that begin with a chosen one: the rest of ``hues`` as they can be seen on the background, in
    their order, without the one that looks like the chosen one, and none beside another it could be mixed up with."""
    left = [readable(h, backgrounds, 3) for h in hues]
    if left:
        left.remove(min(left, key=lambda h: apart(h, accent)))
    out = [accent]
    while left:
        found = next((h for h in left if apart(h, out[-1]) >= 15 and apart(h, accent) >= 8), None)
        out.append(found or max(left, key=lambda h: min(apart(h, out[-1]), apart(h, accent))))
        left.remove(out[-1])
    return tuple(out)


def ink_on(fill: str) -> str:
    """Black or white letters on a colored mark, whichever is easier to read."""
    return "#ffffff" if contrast("#ffffff", fill) >= contrast("#0b0d10", fill) else "#0b0d10"


@dataclass(frozen=True)
class Theme:
    """``series``: the categorical colors in their fixed order. ``other``: what is left over. ``accent``: one measure.
    ``flat``: whether ``background`` is the color behind everything; on a card it can be a gradient or a cover."""

    key: str
    background: str
    surface: str  # tracks of bars, empty cells, artwork that is missing
    text: str
    muted: str
    grid: str
    axis: str
    accent: str
    other: str
    series: tuple[str, ...]
    flat: bool = True

    def color(self, index: int) -> str:
        """The color of a series. Charts never ask for more than there are: the rest is ``other``."""
        return self.series[index] if 0 <= index < len(self.series) else self.other

    def step(self, part: float) -> str:
        """A shade of the accent for a share of the largest value (0 to 1), for heatmaps: five steps, all apart from an
        empty cell."""
        if part <= 0:
            return self.surface
        level = min(5, max(1, int(part * 5 + 0.999999)))
        return mix(self.background, self.accent, (0.26, 0.44, 0.62, 0.81, 1.0)[level - 1])


LIGHT = Theme("light", "#ffffff", "#eceef2", "#0f1217", "#525d6c", "#e4e7ec", "#b9c0ca", "#da6521", "#7d8794",
              ("#da6521", "#0a60be", "#b08418", "#a62d68", "#41972b", "#624dba", "#00a291", "#ae2c35"))  # fmt: skip
DARK = Theme("dark", "#12151a", "#20252c", "#e8ecf1", "#959eab", "#272c34", "#4a525e", "#ed7637", "#8a94a1",
             ("#ed7637", "#2c79d9", "#c4941e", "#c1477f", "#5fb54b", "#7865d5", "#2bb4a2", "#c9484c"))  # fmt: skip
PRINT = LIGHT  # PDF pages are white
THEMES = {"light": LIGHT, "dark": DARK}
