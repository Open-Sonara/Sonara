"""Colors for lamps. Inside, a color is linear light (what LEDs mix) with its strongest channel at 1, and how bright it is stands
beside it as a *level* 0 to 1 in steps the eye sees as even (what a dimmer means). Each adapter turns the two into what its
devices take."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

RGB = tuple[float, float, float]

__all__ = ["NEUTRAL", "RGB", "WARM_WHITE", "blend", "distance", "hex_to_linear", "lamp_color", "luminance", "mix", "one_of", "palette", "sample",
           "soften_red", "srgb_bytes", "to_linear", "to_pwm", "to_srgb", "xy"]  # fmt: skip

PWM_GAMMA = 2.0  # from a level to how long an LED is on; 2.2 would leave too few steps near dark with 8 bits
WARM_WHITE: RGB = (1.0, 0.62, 0.30)
# Calm colors for when nothing says which: warm, amber, dusk
NEUTRAL: tuple[RGB, ...] = (WARM_WHITE, (1.0, 0.45, 0.16), (0.62, 0.36, 1.0))
GRAY = 0.10  # less saturated than this is a gray of a cover: a lamp shows it as white


def to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else float(((c + 0.055) / 1.055) ** 2.4)


def to_srgb(c: float) -> float:
    c = min(1.0, max(0.0, c))
    return c * 12.92 if c <= 0.0031308 else float(1.055 * c ** (1 / 2.4) - 0.055)


def hex_to_linear(value: str) -> RGB:
    raw = value.removeprefix("#")
    r, g, b = (int(raw[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return to_linear(r), to_linear(g), to_linear(b)


def _full(color: RGB) -> RGB:
    top = max(color)
    return (color[0] / top, color[1] / top, color[2] / top) if top > 1e-6 else (0.0, 0.0, 0.0)


def one_of(colors: Sequence[RGB], level: float) -> tuple[RGB, float]:
    """Several colors side by side as one lamp shows them: their mixture, and its level."""
    if len(colors) == 1 and max(colors[0]) > 0.99:
        return colors[0], level
    count = len(colors)
    mean = (
        sum(c[0] for c in colors) / count,
        sum(c[1] for c in colors) / count,
        sum(c[2] for c in colors) / count,
    )
    return _full(mean), level * math.sqrt(max(mean))


def lamp_color(value: str) -> RGB:
    """A color of a cover as a lamp can show it: only its hue and how colorful it is (the level says how bright). Pale ones get
    some color back, because a lamp makes everything paler; grays become a warm white, black too."""
    color = hex_to_linear(value)
    top, low = max(color), min(color)
    if top < 1e-3 or (top - low) / top < GRAY:
        return WARM_WHITE
    r, g, b = _full(color)
    low = min(r, g, b)
    # what is common to all channels is the white in it: take part of it out
    keep = low**1.6
    scale = (1 - keep) / (1 - low) if low < 1 else 0.0
    return soften_red((keep + (r - low) * scale, keep + (g - low) * scale, keep + (b - low) * scale))


def soften_red(color: RGB) -> RGB:
    """The same color, but never a saturated red: red that changes is the most dangerous for people with photosensitive
    epilepsy (WCAG 2.2, "red flash": R / (R + G + B) of 0.8 and more)."""
    r, g, b = color
    total = r + g + b
    if total <= 0 or r / total < 0.79:
        return color
    # raise green (towards orange) more than blue until red is 79 % of the light
    missing = r / 0.79 - total
    return r, g + missing * 0.7, b + missing * 0.3


def palette(values: Iterable[str]) -> tuple[RGB, ...]:
    """The colors of a song for lamps: those that look different on one, at most six. Empty when there's none."""
    found: list[RGB] = []
    for value in values:
        color = lamp_color(value)
        if all(distance(color, other) > 0.12 for other in found):
            found.append(color)
        if len(found) == 6:
            break
    return tuple(found)


def distance(a: RGB, b: RGB) -> float:
    """How far apart two colors are, 0 to 1 (as the screen shows them)."""
    return math.sqrt(sum((to_srgb(x) - to_srgb(y)) ** 2 for x, y in zip(a, b, strict=True)) / 3)


def blend(a: RGB, b: RGB, part: float) -> RGB:
    """Plainly between the two."""
    return a[0] + (b[0] - a[0]) * part, a[1] + (b[1] - a[1]) * part, a[2] + (b[2] - a[2]) * part


def mix(a: RGB, b: RGB, part: float) -> RGB:
    """From ``a`` (0) to ``b`` (1), with full light in between."""
    part = min(1.0, max(0.0, part))
    return _full(blend(a, b, part))


def sample(colors: Sequence[RGB], position: float) -> RGB:
    """The color at ``position`` of a ring made of ``colors`` (0 is the first one, 1 the second, and round again)."""
    if len(colors) == 1:
        return colors[0]
    position %= len(colors)
    index = int(position)
    part = position - index
    part = part * part * (3 - 2 * part)  # stay a little with each color
    return mix(colors[index % len(colors)], colors[(index + 1) % len(colors)], part)


def luminance(color: RGB, level: float) -> float:
    """Relative luminance 0 to 1 of a lamp that shows this (WCAG's weights)."""
    return float((0.2126 * color[0] + 0.7152 * color[1] + 0.0722 * color[2]) * max(0.0, level) ** PWM_GAMMA)


def to_pwm(color: RGB, level: float) -> tuple[int, int, int]:
    """Bytes for LEDs that show a number as it is (no gamma correction on their side)."""
    bright = 255 * min(1.0, max(0.0, level)) ** PWM_GAMMA
    r, g, b = (min(255, max(0, round(c * bright))) for c in color)
    return r, g, b


def srgb_bytes(color: RGB, level: float = 1.0) -> tuple[int, int, int]:
    """Bytes as a screen's color, for devices that correct colors themselves or take the brightness apart."""
    r, g, b = (round(255 * to_srgb(c) * min(1.0, max(0.0, level))) for c in color)
    return r, g, b


Point = tuple[float, float]


def xy(color: RGB, gamut: tuple[Point, Point, Point] | None = None) -> Point:
    """The color as CIE 1931 x and y (sRGB primaries, D65), moved to the nearest one the lamp can show (``gamut``: its red, green
    and blue)."""
    r, g, b = color
    x = 0.4124 * r + 0.3576 * g + 0.1805 * b
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = 0.0193 * r + 0.1192 * g + 0.9505 * b
    total = x + y + z
    point = (x / total, y / total) if total > 1e-9 else (0.3127, 0.3290)
    if gamut is not None and not _inside(point, gamut):
        point = min((_nearest(point, gamut[i], gamut[(i + 1) % 3]) for i in range(3)),
                    key=lambda p: (p[0] - point[0]) ** 2 + (p[1] - point[1]) ** 2)  # fmt: skip
    return round(point[0], 4), round(point[1], 4)


def _cross(a: Point, b: Point, p: Point) -> float:
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def _inside(p: Point, t: tuple[Point, Point, Point]) -> bool:
    signs = [_cross(t[i], t[(i + 1) % 3], p) for i in range(3)]
    return all(s >= 0 for s in signs) or all(s <= 0 for s in signs)


def _nearest(p: Point, a: Point, b: Point) -> Point:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    t = 0.0 if length < 1e-12 else min(1.0, max(0.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length))
    return a[0] + t * dx, a[1] + t * dy
