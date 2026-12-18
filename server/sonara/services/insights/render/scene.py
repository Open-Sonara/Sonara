"""A picture as a list of shapes: rectangles, lines, paths, circles, text and images, put there by the charts and cards and
written as SVG (:meth:`Scene.svg`), PNG (:meth:`Scene.png`) or onto a page of a PDF (``pdf.py``).

The same scene always gives the same bytes: nothing here looks at the clock, the system's fonts or a random number. Every
text is measured when it's put in and cut short with ``…`` where it has no room, so nothing runs into its neighbor. An
SVG holds no script, no link and no address: pictures are embedded, all text is escaped, colors are checked.
"""

from __future__ import annotations

import base64
import hashlib
import html
import io
import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from sonara.services.insights.render import fonts as fonts_module
from sonara.services.insights.render.fonts import FontSet, Shaped
from sonara.services.insights.render.theme import rgb

__all__ = ["Circle", "Gradient", "Line", "Path", "Picture", "Rect", "Rendered", "Scene", "Text", "gradient_image", "picture",
           "rounded_corners", "write"]  # fmt: skip

MAX_SIDE = 4000  # of a scene, in its own units
MAX_PIXELS = 40_000_000  # of a PNG
MAX_ELEMENTS = 60_000
MAX_PICTURE_BYTES = 30 * 1024 * 1024
FAMILY = "Geist, 'Geist Sans', system-ui, -apple-system, 'Segoe UI', Roboto, 'Helvetica Neue', 'Noto Sans', Arial, sans-serif"  # fmt: skip

Anchor = Literal["start", "middle", "end"]
Command = tuple[str, *tuple[float, ...]]


@dataclass(frozen=True, slots=True)
class Gradient:
    """Colors from one side to the other; ``angle`` as in CSS (180: from top to bottom)."""

    colors: tuple[str, ...]
    angle: float = 135


Paint = str | Gradient


@dataclass(frozen=True, slots=True)
class Rect:
    x: float
    y: float
    w: float
    h: float
    fill: Paint
    radius: float = 0
    opacity: float = 1


@dataclass(frozen=True, slots=True)
class Line:
    """Straight pieces from point to point, with round ends. ``dash``: how long a dash and the gap after it are."""

    points: tuple[tuple[float, float], ...]
    color: str
    width: float = 1
    dash: tuple[float, float] | None = None


@dataclass(frozen=True, slots=True)
class Path:
    """A filled outline: ``("M", x, y)``, ``("L", x, y)``, ``("C", x1, y1, x2, y2, x, y)`` and ``("Z",)``."""

    commands: tuple[Command, ...]
    fill: str
    opacity: float = 1


@dataclass(frozen=True, slots=True)
class Circle:
    x: float
    y: float
    r: float
    fill: str


@dataclass(frozen=True, slots=True)
class Text:
    """One line. ``y``: its baseline. ``limit``: the room it was cut to fit in, if any."""

    x: float
    y: float
    text: str
    size: float
    fill: str
    weight: int
    anchor: Anchor
    limit: float | None


@dataclass(frozen=True, slots=True, eq=False)
class Picture:
    x: float
    y: float
    w: float
    h: float
    image: Image.Image
    radius: float = 0


Element = Rect | Line | Path | Circle | Text | Picture


@dataclass(frozen=True, slots=True)
class Rendered:
    """A finished file. ``lost``: how many different texts in it have letters no font could draw."""

    data: bytes
    media_type: str
    lost: int = 0

    @property
    def notes(self) -> list[str]:
        """What to tell the person about it."""
        found = fonts_module.note(self.lost)
        return [found] if found else []


def picture(data: bytes | None) -> Image.Image | None:
    """Somebody's image file, upright and without transparency or metadata; None when it isn't a picture that can be read
    (or one large enough to fill the memory)."""
    if not data or len(data) > MAX_PICTURE_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "GIF", "BMP")) as image:
            if image.width * image.height > MAX_PIXELS or min(image.size) < 1:
                return None
            image.draft("RGB", (1600, 1600))
            upright = ImageOps.exif_transpose(image)
            if upright.mode in ("RGBA", "LA", "PA") or "transparency" in upright.info:
                behind = Image.new("RGBA", upright.size, "#ffffff")
                behind.alpha_composite(upright.convert("RGBA"))
                upright = behind
            found = upright.convert("RGB")
    except Exception:  # decoders fail in many ways on broken files
        return None
    found.info = {}
    return found


def _number(value: float) -> float:
    if not math.isfinite(value) or abs(value) > 1_000_000:
        raise ValueError("a place or size in a picture must be a number")
    return float(value)


class Scene:
    """``title`` and ``description`` are what a screen reader says about an SVG."""

    def __init__(self, width: float, height: float, *, background: Paint = "#ffffff", title: str = "",
                 description: str = "", fonts: FontSet | None = None) -> None:  # fmt: skip
        if not (1 <= _number(width) <= MAX_SIDE and 1 <= _number(height) <= MAX_SIDE):
            raise ValueError(f"a picture can be 1 to {MAX_SIDE} units wide and high")
        self.width, self.height = float(width), float(height)
        self.title, self.description = fonts_module.clean(title, 300), fonts_module.clean(description, 2000)
        self.fonts = fonts or fonts_module.font_set()
        self.elements: list[Element] = []
        self.rect(0, 0, width, height, background)

    def _add(self, element: Element) -> None:
        if len(self.elements) >= MAX_ELEMENTS:
            raise ValueError("too much for one picture")
        self.elements.append(element)

    # - putting things in -

    def rect(self, x: float, y: float, w: float, h: float, fill: Paint, *, radius: float = 0,
             opacity: float = 1) -> None:  # fmt: skip
        if _number(w) <= 0 or _number(h) <= 0:
            return
        for color in fill.colors if isinstance(fill, Gradient) else (fill,):
            rgb(color)
        self._add(Rect(_number(x), _number(y), w, h, fill, min(max(_number(radius), 0), w / 2, h / 2),
                       min(max(opacity, 0.0), 1.0)))  # fmt: skip

    def bar(self, x: float, y: float, w: float, h: float, fill: str, *, radius: float = 4,
            end: Literal["top", "right"] = "right") -> None:  # fmt: skip
        """A bar: round where its value ends, square where it starts."""
        if _number(w) <= 0 or _number(h) <= 0:
            return
        r = min(radius, w if end == "right" else w / 2, h / 2 if end == "right" else h)
        k = r * 0.4477  # where the handles of a quarter circle are, from its corner
        right, bottom = x + w, y + h
        if end == "right":
            self.path([("M", x, y), ("L", right - r, y), ("C", right - k, y, right, y + k, right, y + r),
                       ("L", right, bottom - r), ("C", right, bottom - k, right - k, bottom, right - r, bottom),
                       ("L", x, bottom), ("Z",)], fill)  # fmt: skip
        else:
            self.path([("M", x, bottom), ("L", x, y + r), ("C", x, y + k, x + k, y, x + r, y), ("L", right - r, y),
                       ("C", right - k, y, right, y + k, right, y + r), ("L", right, bottom), ("Z",)], fill)  # fmt: skip

    def line(self, points: Iterable[tuple[float, float]], color: str, *, width: float = 1,
             dash: tuple[float, float] | None = None) -> None:  # fmt: skip
        found = tuple((_number(x), _number(y)) for x, y in points)
        rgb(color)
        if len(found) >= 2 and width > 0:
            self._add(Line(found, color, width, dash))

    def path(self, commands: Iterable[Command], fill: str, *, opacity: float = 1) -> None:
        rgb(fill)
        found = tuple(commands)
        for command in found:
            if len(command) != {"M": 3, "L": 3, "C": 7, "Z": 1}.get(command[0], 0):
                raise ValueError("not a path")
            for value in command[1:]:
                _number(value)
        if len(found) >= 3 and found[0][0] == "M":
            self._add(Path(found, fill, min(max(opacity, 0.0), 1.0)))

    def circle(self, x: float, y: float, r: float, fill: str) -> None:
        rgb(fill)
        if _number(r) > 0:
            self._add(Circle(_number(x), _number(y), r, fill))

    def ring(
        self, x: float, y: float, outer: float, inner: float, start: float, end: float, fill: str
    ) -> None:
        """A piece of a ring; ``start`` and ``end`` in turns (0 to 1), from the top, clockwise."""
        if end - start >= 0.9999:
            end = start + 0.9999
        if end <= start or outer <= inner:
            return
        commands: list[Command] = [("M", *_on(x, y, outer, start))]
        commands += _arc(x, y, outer, start, end)
        commands.append(("L", *_on(x, y, inner, end)))
        commands += _arc(x, y, inner, end, start) if inner > 0 else []
        self.path([*commands, ("Z",)], fill)

    def text(self, x: float, y: float, value: object, size: float, fill: str, *, weight: int = fonts_module.REGULAR,
             anchor: Anchor = "start", width: float | None = None, lines: int = 1,
             leading: float = 1.3) -> float:  # fmt: skip
        """Text with its first baseline at ``y``, in at most ``lines`` lines of ``width``; returns the last baseline."""
        rgb(fill)
        _number(x), _number(y), _number(size)
        if width is None:
            found = [fonts_module.clean(value)]
        elif width <= 0:
            return y
        elif lines > 1:
            found = self.fonts.wrap(value, size, width, lines, weight)
        else:
            found = [self.fonts.fit(value, size, width, weight)]
        for n, line in enumerate(found):
            if line:
                self._add(Text(x, y + n * size * leading, line, size, fill, weight, anchor, width))
        return y + max(0, len(found) - 1) * size * leading

    def measure(self, value: object, size: float, weight: int = fonts_module.REGULAR) -> float:
        return self.fonts.width(value, size, weight)

    def picture(self, x: float, y: float, w: float, h: float, image: Image.Image | None, *, radius: float = 0,
                blur: bool = False) -> bool:  # fmt: skip
        """An image (from :func:`picture`), cut to fill its place; False when there is none. ``blur``: only its colors."""
        if image is None or w < 1 or h < 1:
            return False
        if blur:
            small = ImageOps.fit(image, (max(8, round(w / 12)), max(8, round(h / 12))), Image.Resampling.BOX)
            found = small.filter(ImageFilter.GaussianBlur(min(small.size) / 12))
        else:
            most = min(3.0, max(1.0, min(image.width / w, image.height / h)))
            found = ImageOps.fit(
                image, (max(1, round(w * most)), max(1, round(h * most))), Image.Resampling.LANCZOS
            )
        self._add(Picture(_number(x), _number(y), w, h, found, min(max(radius, 0), w / 2, h / 2)))
        return True

    # - files -

    def texts(self) -> Iterator[tuple[Text, Shaped]]:
        for e in self.elements:
            if isinstance(e, Text):
                yield e, self.fonts.shape(e.text, e.weight)

    @property
    def lost(self) -> int:
        """How many different texts have letters no font can draw (an SVG shows them all the same)."""
        return len({t.text for t, shaped in self.texts() if shaped.lost})

    def svg(self) -> Rendered:
        return Rendered(_svg(self).encode("utf-8"), "image/svg+xml")

    def png(self, scale: float = 2) -> Rendered:
        """``scale``: pixels per unit, 1 to 3."""
        if not 1 <= scale <= 3:
            raise ValueError("scale: 1 to 3")
        size = (round(self.width * scale), round(self.height * scale))
        if size[0] * size[1] > MAX_PIXELS:
            raise ValueError("the picture would have too many pixels")
        image = _Painter(self, size, scale).paint()
        out = io.BytesIO()
        image.save(out, "PNG", compress_level=6)
        return Rendered(out.getvalue(), "image/png", self.lost)


def _on(x: float, y: float, r: float, turn: float) -> tuple[float, float]:
    angle = turn * 2 * math.pi
    return x + r * math.sin(angle), y - r * math.cos(angle)


def _arc(x: float, y: float, r: float, start: float, end: float) -> list[Command]:
    """A part of a circle as curves of at most an eighth of a turn."""
    pieces = max(1, math.ceil(abs(end - start) * 8))
    step = (end - start) / pieces
    handle = 4 / 3 * math.tan(step * 2 * math.pi / 4) * r
    out: list[Command] = []
    for n in range(pieces):
        a, b = start + n * step, start + (n + 1) * step
        (x0, y0), (x3, y3) = _on(x, y, r, a), _on(x, y, r, b)
        (ca, sa), (cb, sb) = ((math.cos(t * 2 * math.pi), math.sin(t * 2 * math.pi)) for t in (a, b))
        out.append(("C", x0 + handle * ca, y0 + handle * sa, x3 - handle * cb, y3 - handle * sb, x3, y3))
    return out


def _across(w: float, h: float, angle: float) -> tuple[float, float, float, float]:
    """Where a gradient starts and ends in a box, as CSS does it."""
    dx, dy = math.sin(math.radians(angle)), -math.cos(math.radians(angle))
    half = (abs(w * dx) + abs(h * dy)) / 2
    return w / 2 - dx * half, h / 2 - dy * half, w / 2 + dx * half, h / 2 + dy * half


# --- SVG ------------------------------------------------------------------------------------------------------------


def _n(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _svg(scene: Scene) -> str:
    w, h = _n(scene.width), _n(scene.height)
    # several pictures can stand on one page: their inner names mustn't be the same unless they mean the same
    named = [f"{n}|{_place(e)}" for n, e in enumerate(scene.elements) if isinstance(e, Rect | Picture)]
    made_of = "|".join([scene.title, scene.description, *named])
    key = "s" + hashlib.sha256(made_of.encode("utf-8", "replace")).hexdigest()[:10]
    words = " ".join(f"{key}{part}" for part, text in (("t", scene.title), ("d", scene.description)) if text)
    labels = f' aria-labelledby="{words}"' if words else ""
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img"'
           f'{labels} font-family="{html.escape(FAMILY)}">']  # fmt: skip
    if scene.title:
        out.append(f'<title id="{key}t">{html.escape(scene.title, quote=False)}</title>')
    if scene.description:
        out.append(f'<desc id="{key}d">{html.escape(scene.description, quote=False)}</desc>')
    for n, element in enumerate(scene.elements):
        out.append(_svg_element(scene, element, f"{key}{n}"))
    out.append("</svg>")
    return "".join(out)


def _place(e: Rect | Picture) -> str:
    return f"{e.x},{e.y},{e.w},{e.h},{e.radius},{e.fill if isinstance(e, Rect) else ''}"


def _opacity(value: float) -> str:
    return f' fill-opacity="{_n(value)}"' if value < 1 else ""


def _svg_element(scene: Scene, e: Element, key: str) -> str:
    match e:
        case Rect():
            before, fill = "", e.fill
            if isinstance(fill, Gradient):
                x1, y1, x2, y2 = _across(e.w, e.h, fill.angle)
                last = max(1, len(fill.colors) - 1)
                stops = "".join(
                    f'<stop offset="{_n(i / last)}" stop-color="{c}"/>' for i, c in enumerate(fill.colors)
                )
                before = (f'<linearGradient id="{key}" gradientUnits="userSpaceOnUse" x1="{_n(e.x + x1)}" '
                          f'y1="{_n(e.y + y1)}" x2="{_n(e.x + x2)}" y2="{_n(e.y + y2)}">{stops}</linearGradient>')  # fmt: skip
                fill = f"url(#{key})"
            radius = f' rx="{_n(e.radius)}"' if e.radius else ""
            return (f'{before}<rect x="{_n(e.x)}" y="{_n(e.y)}" width="{_n(e.w)}" height="{_n(e.h)}"{radius} '
                    f'fill="{fill}"{_opacity(e.opacity)}/>')  # fmt: skip
        case Line():
            dash = f' stroke-dasharray="{_n(e.dash[0])} {_n(e.dash[1])}"' if e.dash else ""
            ends = "butt" if e.dash or len(e.points) == 2 else "round"
            points = " ".join(f"{_n(x)},{_n(y)}" for x, y in e.points)
            return (f'<polyline points="{points}" fill="none" stroke="{e.color}" stroke-width="{_n(e.width)}" '
                    f'stroke-linecap="{ends}" stroke-linejoin="round"{dash}/>')  # fmt: skip
        case Path():
            d = "".join(c[0] + " ".join(_n(v) for v in c[1:]) for c in e.commands)
            return f'<path d="{d}" fill="{e.fill}"{_opacity(e.opacity)}/>'
        case Circle():
            return f'<circle cx="{_n(e.x)}" cy="{_n(e.y)}" r="{_n(e.r)}" fill="{e.fill}"/>'
        case Picture():
            href = _embedded(e.image)
            clip = f' clip-path="url(#{key})"' if e.radius else ""
            shape = (f'<clipPath id="{key}"><rect x="{_n(e.x)}" y="{_n(e.y)}" width="{_n(e.w)}" height="{_n(e.h)}" '
                     f'rx="{_n(e.radius)}"/></clipPath>') if e.radius else ""  # fmt: skip
            return (f'{shape}<image href="{href}" x="{_n(e.x)}" y="{_n(e.y)}" width="{_n(e.w)}" height="{_n(e.h)}" '
                    f'preserveAspectRatio="none"{clip}/>')  # fmt: skip
        case Text():
            shaped = scene.fonts.shape(e.text, e.weight)
            anchor = e.anchor
            turned = ""
            if shaped.rtl:  # "start" is the right end of such a text
                turned = ' direction="rtl"'
                anchor = {"start": "end", "end": "start"}.get(anchor, anchor)  # type: ignore[assignment]
            width = shaped.width * e.size
            # the viewer's font may be wider than ours: text that only just fits is held to its width
            held = (f' textLength="{_n(width)}" lengthAdjust="spacingAndGlyphs"'
                    if e.limit is not None and width > e.limit * 0.85 else "")  # fmt: skip
            return (f'<text x="{_n(e.x)}" y="{_n(e.y)}" font-size="{_n(e.size)}" font-weight="{e.weight}" fill="{e.fill}"'
                    f'{"" if anchor == "start" else f" text-anchor={chr(34)}{anchor}{chr(34)}"}{turned}{held}>'
                    f"{html.escape(e.text, quote=False)}</text>")  # fmt: skip


def _embedded(image: Image.Image) -> str:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=86, subsampling=0)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


# --- PNG ------------------------------------------------------------------------------------------------------------


def gradient_image(size: tuple[int, int], fill: Gradient) -> Image.Image:
    stops = [rgb(c) for c in fill.colors]
    if len(stops) == 1:
        return Image.new("RGB", size, stops[0])
    w, h = size
    x1, y1, x2, y2 = _across(w, h, fill.angle)
    dx, dy = x2 - x1, y2 - y1
    length = dx * dx + dy * dy or 1.0
    at = (np.arange(w)[None, :] + 0.5 - x1) * dx / length + (np.arange(h)[:, None] + 0.5 - y1) * dy / length
    at = np.clip(at, 0, 1)
    places = np.linspace(0, 1, len(stops))
    channels = [np.interp(at, places, [stop[c] for stop in stops]) for c in range(3)]
    return Image.fromarray(np.floor(np.stack(channels, axis=-1) + 0.5).astype(np.uint8))


class _Painter:
    """Draws a scene in pixels. Edges are smooth: a shape's outline is drawn several times as large and averaged."""

    def __init__(self, scene: Scene, size: tuple[int, int], scale: float) -> None:
        self.scene, self.scale = scene, scale
        self.image = Image.new("RGB", size, "#ffffff")
        self.pen = ImageDraw.Draw(self.image)

    def paint(self) -> Image.Image:
        for e in self.scene.elements:
            match e:
                case Rect():
                    self._rect(e)
                case Line():
                    self._line(e)
                case Path():
                    self._path(e)
                case Circle():
                    self._circle(e)
                case Picture():
                    self._picture(e)
                case Text():
                    self._text(e)
        return self.image

    def _box(self, x: float, y: float, w: float, h: float) -> tuple[int, int, int, int]:
        """On whole pixels, so that straight edges are sharp; at least one pixel."""
        s, half = self.scale, fonts_module.rounded
        left, top = half(x * s), half(y * s)
        return left, top, max(left + 1, half((x + w) * s)), max(top + 1, half((y + h) * s))

    def _stamp(self, box: tuple[float, float, float, float], fill: str, opacity: float,
               draw: Callable[[ImageDraw.ImageDraw, int, int, int], None]) -> None:  # fmt: skip
        left, top = max(0, math.floor(box[0]) - 1), max(0, math.floor(box[1]) - 1)
        right, bottom = (
            min(self.image.width, math.ceil(box[2]) + 1),
            min(self.image.height, math.ceil(box[3]) + 1),
        )
        if right <= left or bottom <= top:
            return
        w, h = right - left, bottom - top
        larger = min(4, max(2, int(math.sqrt(MAX_PIXELS / (w * h)))))
        mask = Image.new("L", (w * larger, h * larger), 0)
        draw(ImageDraw.Draw(mask), larger, left, top)
        mask = mask.reduce(larger)
        if opacity < 1:
            mask = mask.point([fonts_module.rounded(v * opacity) for v in range(256)])
        self.image.paste(rgb(fill), (left, top), mask)

    def _rect(self, e: Rect) -> None:
        box = self._box(e.x, e.y, e.w, e.h)
        size = (box[2] - box[0], box[3] - box[1])
        plain = not isinstance(e.fill, Gradient)
        if plain and not e.radius and e.opacity >= 1:
            self.pen.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=e.fill)  # type: ignore[arg-type]
            return
        mask = rounded_corners(size, e.radius * self.scale) if e.radius else Image.new("L", size, 255)
        if e.opacity < 1:
            mask = mask.point([fonts_module.rounded(v * e.opacity) for v in range(256)])
        if isinstance(e.fill, Gradient):
            self.image.paste(gradient_image(size, e.fill), box[:2], mask)
        else:
            self.image.paste(rgb(e.fill), box, mask)

    def _line(self, e: Line) -> None:
        s = self.scale
        for points in _dashes(e.points, e.dash) if e.dash else (e.points,):
            xs, ys = [p[0] for p in points], [p[1] for p in points]
            if len(points) == 2 and (
                xs[0] == xs[1] or ys[0] == ys[1]
            ):  # on whole pixels: a hairline stays one
                across = max(1, fonts_module.rounded(e.width * s))
                x0, x1 = sorted(fonts_module.rounded(x * s) for x in xs)
                y0, y1 = sorted(fonts_module.rounded(y * s) for y in ys)
                if y0 == y1:
                    top = y0 - across // 2
                    self.pen.rectangle((x0, top, max(x0, x1 - 1), top + across - 1), fill=e.color)
                else:
                    left = x0 - across // 2
                    self.pen.rectangle((left, y0, left + across - 1, max(y0, y1 - 1)), fill=e.color)
                continue
            half = e.width / 2 * s
            box = (min(xs) * s - half, min(ys) * s - half, max(xs) * s + half, max(ys) * s + half)

            def draw(pen: ImageDraw.ImageDraw, k: int, left: int, top: int,
                     points: Sequence[tuple[float, float]] = points, half: float = half) -> None:  # fmt: skip
                at = [((x * s - left) * k, (y * s - top) * k) for x, y in points]
                pen.line(at, fill=255, width=max(1, round(half * 2 * k)), joint="curve")
                r = half * k
                for x, y in (at[0], at[-1]):
                    pen.ellipse((x - r, y - r, x + r, y + r), fill=255)

            self._stamp(box, e.color, 1, draw)

    def _path(self, e: Path) -> None:
        s = self.scale
        outlines = [[(x * s, y * s) for x, y in points] for points in flat(e.commands, 0.15 / s)]
        everything = [p for points in outlines for p in points]
        if not everything:
            return
        xs, ys = [p[0] for p in everything], [p[1] for p in everything]

        def draw(pen: ImageDraw.ImageDraw, k: int, left: int, top: int) -> None:
            for points in outlines:
                if len(points) >= 3:
                    pen.polygon([((x - left) * k, (y - top) * k) for x, y in points], fill=255)

        self._stamp((min(xs), min(ys), max(xs), max(ys)), e.fill, e.opacity, draw)

    def _circle(self, e: Circle) -> None:
        s = self.scale
        x, y, r = e.x * s, e.y * s, e.r * s

        def draw(pen: ImageDraw.ImageDraw, k: int, left: int, top: int) -> None:
            pen.ellipse(
                ((x - r - left) * k, (y - r - top) * k, (x + r - left) * k, (y + r - top) * k), fill=255
            )

        self._stamp((x - r, y - r, x + r, y + r), e.fill, 1, draw)

    def _picture(self, e: Picture) -> None:
        box = self._box(e.x, e.y, e.w, e.h)
        size = (box[2] - box[0], box[3] - box[1])
        shrinks = e.image.width >= size[0]
        image = e.image.resize(size, Image.Resampling.LANCZOS if shrinks else Image.Resampling.BICUBIC)
        self.image.paste(image, box[:2], rounded_corners(size, e.radius * self.scale) if e.radius else None)

    def _text(self, e: Text) -> None:
        shaped = self.scene.fonts.shape(e.text, e.weight)
        x = e.x - {"start": 0, "middle": 0.5, "end": 1}[e.anchor] * shaped.drawn * e.size
        write(self.image, shaped, x * self.scale, e.y * self.scale, e.size * self.scale, e.fill)


def write(image: Image.Image, shaped: Shaped, x: float, y: float, size: float, color: str) -> None:
    """A line of text into an RGB picture, or an RGBA one that may be transparent there: from ``x`` on, standing on ``y``."""
    # letters are drawn larger and made smaller: at their own size each would be moved to a whole pixel, and a long line
    # would end several pixels away from where it was measured to end
    larger = 4 if size <= 80 else 2
    base = fonts_module.rounded(y)
    for run in shaped.runs:
        if run.text.isspace():
            continue
        font = run.face.font(size * larger, shaping=run.shaping)
        start = x + run.x * size
        at = math.floor(start)
        across = font.getlength(run.text) / (run.width * size) if run.width else larger  # about ``larger``
        box = font.getbbox(run.text, anchor="ls")
        left, top = math.floor(box[0] / across) - 1, math.floor(box[1] / larger) - 1
        w, h = math.ceil(box[2] / across) + 2 - left, math.ceil(box[3] / larger) + 1 - top
        if at + left > image.width or at + left + w < 0 or not 0 < w * h * larger**2 <= MAX_PIXELS:
            continue
        mask = Image.new("L", (math.ceil(w * across), h * larger), 0)
        place = ((start - at - left) * across, -top * larger)
        ImageDraw.Draw(mask).text(place, run.text, font=font, fill=255, anchor="ls")
        mask = mask.resize((w, h), Image.Resampling.BOX, box=(0, 0, w * across, h * larger))
        if image.mode == "RGBA":
            layer = Image.new("RGBA", mask.size, rgb(color))
            layer.putalpha(mask)
            whole = Image.new("RGBA", image.size, (*rgb(color), 0))
            whole.paste(layer, (at + left, base + top))
            image.alpha_composite(whole)
        else:
            image.paste(rgb(color), (at + left, base + top), mask)


def rounded_corners(size: tuple[int, int], radius: float) -> Image.Image:
    """A box with round corners as a mask."""
    w, h = size
    larger = min(4, max(1, int(math.sqrt(MAX_PIXELS / (w * h)))))
    mask = Image.new("L", (w * larger, h * larger), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, w * larger - 1, h * larger - 1), radius=radius * larger, fill=255
    )
    return mask.reduce(larger) if larger > 1 else mask


def flat(commands: Iterable[Command], least: float = 0.1) -> list[list[tuple[float, float]]]:
    """A path's outlines as straight pieces, so short that the corners can't be seen."""
    out: list[list[tuple[float, float]]] = []
    for name, *v in commands:
        if name == "M":
            out.append([(v[0], v[1])])
        elif name == "L" and out:
            out[-1].append((v[0], v[1]))
        elif name == "C" and out:
            x0, y0 = out[-1][-1]
            length = math.dist((x0, y0), v[:2]) + math.dist(v[:2], v[2:4]) + math.dist(v[2:4], v[4:6])
            pieces = min(64, max(4, int(math.sqrt(length / max(least, 0.01)))))
            for n in range(1, pieces + 1):
                t = n / pieces
                a, b, c, d = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t**3
                out[-1].append(
                    (a * x0 + b * v[0] + c * v[2] + d * v[4], a * y0 + b * v[1] + c * v[3] + d * v[5])
                )
    return out


def _dashes(
    points: Sequence[tuple[float, float]], dash: tuple[float, float]
) -> Iterator[tuple[tuple[float, float], ...]]:
    """The dashes of a line, piece by piece (at most 2,000)."""
    on, off = max(dash[0], 0.5), max(dash[1], 0.5)
    made = 0
    for (x0, y0), (x1, y1) in pairwise(points):
        length = math.dist((x0, y0), (x1, y1))
        at = 0.0
        while at < length and made < 2000:
            end = min(at + on, length)
            a, b = at / length, end / length
            yield (x0 + (x1 - x0) * a, y0 + (y1 - y0) * a), (x0 + (x1 - x0) * b, y0 + (y1 - y0) * b)
            at += on + off
            made += 1
