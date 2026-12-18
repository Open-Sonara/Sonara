"""Statistics as a picture to share (§58.40): what a design may say (:class:`CardDesign`), what a card holds
(:class:`CardContent`, with a function for every kind) and the picture made from both (:func:`draw`).

**A design** is data, also the ``content.design`` of an ``insights_card`` template: a format, a layout, colors, whether
pictures, the period and the person's name are shown. It holds no code, no SVG, no file names and no addresses. Colors
nobody could read are refused (:func:`parse`) or moved to the nearest readable shade (:func:`corrected`).

**Content** is plain JSON that can be stored with a share and drawn again. Pictures are only names in it; whoever draws the
card passes their bytes, after checking that they may still be shown. Nothing on a card is there that isn't in its
content: no address of the server, no account name, no number that wasn't asked for. The small "Sonara" in the corner can
be turned off.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Annotated, Any, Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from sonara.core.errors import ValidationFailed
from sonara.services.insights.render.charts import Box, draw_chart
from sonara.services.insights.render.fonts import BOLD, REGULAR, FontSet, clean, font_set
from sonara.services.insights.render.scene import Gradient, Scene, picture
from sonara.services.insights.render.spec import ChartSpec, Words, describe
from sonara.services.insights.render.theme import (
    DARK,
    LIGHT,
    Theme,
    contrast,
    mix,
    readable,
    series_from,
    worst,
)
from sonara.services.insights.render.values import format_value, listening, plural

__all__ = ["DESIGNS", "FORMAT", "FORMATS", "FORMAT_VERSION", "BuiltIn", "CardContent", "CardDesign", "Entry", "Fact",
           "achievement", "blend_numbers", "corrected", "digest", "discovery", "draw", "favorite_artist", "favorite_track",
           "genre_distribution", "heatmap", "listening_time", "parse", "portable", "taste_profile", "top_artists",
           "top_tracks"]  # fmt: skip

FORMAT = "sonara.insights_card"
FORMAT_VERSION = 1
MAX_BYTES = 16 * 1024
RENDERER = 1  # goes up when the same card looks different than before, so stored pictures are drawn again
FORMATS: dict[str, tuple[int, int]] = {"story": (1080, 1920), "square": (1080, 1080), "wide": (1200, 630)}

Color = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$", to_lower=True)]
Kind = Literal["favorite_track", "favorite_artist", "top_tracks", "top_artists", "listening_time", "genres", "heatmap",
               "discovery", "achievement", "taste_profile", "blend"]  # fmt: skip


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- what a design may say --------------------------------------------------------------------------------------------


class CardColors(_Part):
    """``background``: one color, or two or three that run into each other at ``angle`` (as in CSS). ``text`` is for all
    writing, ``accent`` for bars and marks."""

    background: tuple[Color, ...] = Field(default=("#12151a",), min_length=1, max_length=3)
    angle: int = Field(default=160, ge=0, le=359)
    text: Color = "#f2f5f8"
    accent: Color = "#ed7637"


class CardDesign(_Part):
    """``format``: 1080 by 1920, 1080 by 1080 or 1200 by 630. ``layout``: ``stack`` (picture, then words) or ``poster`` (the words
    as large as they fit). ``artwork``: covers and artist pictures beside the words, also blurred behind everything, or
    not at all. The person's name is off until somebody turns it on."""

    format: Literal["story", "square", "wide"] = "square"
    layout: Literal["stack", "poster"] = "stack"
    align: Literal["left", "center"] = "left"
    artwork: Literal["none", "tile", "backdrop"] = "tile"
    colors: CardColors = CardColors()
    show_period: bool = True
    show_name: bool = False
    show_mark: bool = True

    @model_validator(mode="after")
    def _can_be_read(self) -> CardDesign:
        behind = _shades(self.colors)
        for field, what, least in (("text", "read", 4.5), ("accent", "seen", 3)):
            color = getattr(self.colors, field)
            if (found := worst(color, behind)) < least:
                better = readable(color, behind, least)
                instead = (
                    f"; {better} can be {what}"
                    if worst(better, behind) >= least
                    else "; use backgrounds closer to each other"
                )
                raise ValueError(
                    f"colors.{field}: too close to the background ({found:.1f}:1, needs {least}:1){instead}."
                )
        return self

    @property
    def size(self) -> tuple[int, int]:
        return FORMATS[self.format]


def _shades(colors: CardColors) -> tuple[str, ...]:
    """The background's colors, and some between them: those can be darker than both ends."""
    out = list(colors.background)
    for a, b in pairwise(colors.background):
        out += [mix(a, b, n / 8) for n in range(1, 8)]
    return tuple(out)


def corrected(design: Mapping[str, Any]) -> tuple[CardDesign, list[str]]:
    """A design whose colors are moved to the nearest readable shade where they need it, and the fields that were changed.
    For colors a person is still choosing; everything else that is wrong raises pydantic's ValidationError."""
    asked = CardColors.model_validate(dict(design).get("colors") or {})
    background = asked.background
    while True:
        behind = _shades(asked.model_copy(update={"background": background}))
        text, accent = readable(asked.text, behind), readable(asked.accent, behind, 3)
        if worst(text, behind) >= 4.5 or len(background) == 1:
            break
        background = background[:-1]  # black beside white: no letters can be read on both
    fixed = CardColors(background=background, angle=asked.angle, text=text, accent=accent)
    changed = [
        f"colors.{name}"
        for name in ("background", "text", "accent")
        if getattr(asked, name) != getattr(fixed, name)
    ]
    return CardDesign.model_validate({**dict(design), "colors": fixed}), changed


@dataclass(frozen=True, slots=True)
class BuiltIn:
    """A design Sonara comes with."""

    key: str
    name: str
    description: str
    design: CardDesign


DESIGNS: dict[str, BuiltIn] = {b.key: b for b in (
    BuiltIn("ink", "Ink", "Light text on near-black with orange bars.",
            CardDesign(colors=CardColors(background=("#12151a", "#241a1c"), accent="#ed7637"))),
    BuiltIn("daylight", "Daylight", "Dark text on pale blue-gray with blue bars.",
            CardDesign(colors=CardColors(background=("#f6f7f9", "#e3e9f2"), angle=180, text="#0f1217", accent="#0a60be"))),
    BuiltIn("cover", "Cover", "The artwork, blurred, behind everything; centered.",
            CardDesign(artwork="backdrop", align="center",
                       colors=CardColors(background=("#14161b",), text="#ffffff", accent="#ffffff"))),
    BuiltIn("signal", "Signal", "Large words on red, without pictures.",
            CardDesign(layout="poster", artwork="none",
                       colors=CardColors(background=("#b8320f", "#8f1d3c"), text="#ffffff", accent="#ffd9a0"))),
    BuiltIn("evening", "Evening", "Light text on deep blue and green.",
            CardDesign(colors=CardColors(background=("#10243f", "#123c48", "#0d2b33"), text="#eef6f7", accent="#5fd0bd"))),
    BuiltIn("plain", "Plain", "Black on white, without pictures.",
            CardDesign(artwork="none", colors=CardColors(background=("#ffffff",), text="#0f1217", accent="#0f1217"))),
)}  # fmt: skip


def parse(content: Any) -> tuple[str, str, CardDesign]:
    """An ``insights_card`` file: ``(name, description, design)``. ValidationFailed (fields under ``content``) when this
    server can't read it or the card couldn't be."""
    if not isinstance(content, dict):
        raise ValidationFailed({"content": ["A statistics card file (a JSON object)."]})
    try:
        size = len(
            json.dumps(content, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode(
                "utf-8", "replace"
            )
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValidationFailed({"content": ["The file holds values that aren't JSON."]}) from exc
    if size > MAX_BYTES:
        raise ValidationFailed({"content": [f"A card design can be at most {MAX_BYTES // 1024} KB."]})
    if content.get("format") != FORMAT:
        raise ValidationFailed(
            {"content.format": [f'This isn\'t a statistics card design ("format": "{FORMAT}").']}
        )
    version = content.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValidationFailed({"content.version": ["Not a format version Sonara knows."]})
    if version > FORMAT_VERSION:
        raise ValidationFailed(
            {
                "content.version": [
                    f"Made with a newer Sonara (format version {version}); update Sonara to use it."
                ]
            }
        )
    fields: dict[str, list[str]] = {}
    for key in sorted(set(content) - {"format", "version", "name", "description", "design"}):
        fields[f"content.{key[:64]}"] = ["Unknown field."]
    name, description = content.get("name"), content.get("description", "")
    if not isinstance(name, str) or not (name := clean(name)) or len(name) > 100:
        fields["content.name"] = ["A name of 1 to 100 characters."]
    if not isinstance(description, str) or len(description) > 1000:
        fields["content.description"] = ["Text of at most 1000 characters."]
    design = None
    try:
        design = CardDesign.model_validate_json(json.dumps(content.get("design")), strict=True)
    except ValidationError as exc:
        for err in exc.errors():
            text = str(err["msg"]).removeprefix("Value error, ")
            where = ".".join(["content.design", *(str(p) for p in err["loc"])])
            if named := re.match(r"(colors\.(?:text|accent)): ", text):
                where, text = f"content.design.{named[1]}", text[named.end() :].capitalize()
            fields.setdefault(where, []).append(text)
    if fields or design is None:
        raise ValidationFailed(fields)
    return str(name), clean(description, 1000), design


def portable(name: str, description: str, design: CardDesign) -> dict[str, Any]:
    """The file :func:`parse` reads."""
    return {"format": FORMAT, "version": FORMAT_VERSION, "name": name, "description": description,
            "design": design.model_dump(mode="json")}  # fmt: skip


# --- what a card holds --------------------------------------------------------------------------------------------------


class Fact(_Part):
    """A number in words, and what it says."""

    value: Words
    label: Words


class Entry(_Part):
    """A track, an artist, a genre. ``picture``: the name under which :func:`draw` gets the image. ``part``: how long its
    bar is (0 to 1)."""

    title: Words
    detail: Words = ""
    value: Words = ""
    picture: str | None = Field(default=None, max_length=200)
    part: float | None = Field(default=None, ge=0, le=1)


class CardContent(_Part):
    """Use the functions below to make one. ``name``: the person's display name; a design decides whether it's shown.
    ``notes``: what the numbers rest on, when a reader should know ("Estimated", "Since June 2026")."""

    kind: Kind
    heading: Words
    period: Words = ""
    name: Words = ""
    lead: Entry | None = None
    number: Fact | None = None
    entries: tuple[Entry, ...] = Field(default=(), max_length=10)
    facts: tuple[Fact, ...] = Field(default=(), max_length=4)
    chart: ChartSpec | None = None
    backdrop: str | None = Field(default=None, max_length=200)
    notes: tuple[Words, ...] = Field(default=(), max_length=2)

    @model_validator(mode="after")
    def _has_something(self) -> CardContent:
        if not (self.lead or self.number or self.entries or self.chart or self.facts):
            raise ValueError("a card needs something to show")
        return self

    def picture_names(self) -> list[str]:
        """The pictures this card wants, in order; each once."""
        wanted = [self.backdrop, self.lead.picture if self.lead else None, *(e.picture for e in self.entries)]
        wanted += list(self.chart.pictures) if self.chart else []
        return list(dict.fromkeys(p for p in wanted if p))


def _numbers(plays: int | None, listened_ms: int | None, *more: Fact | None) -> tuple[Fact, ...]:
    out = []
    if plays is not None:
        out.append(Fact(value=format_value(plays), label="play" if plays == 1 else "plays"))
    if listened_ms is not None:
        out.append(Fact(value=listening(listened_ms), label="listened"))
    return tuple([*out, *(f for f in more if f is not None)][:4])


def favorite_track(*, title: str, artists: str, period: str = "", name: str = "", plays: int | None = None,
                   listened_ms: int | None = None, picture: str | None = None, heading: str = "Favorite track",
                   notes: Sequence[str] = ()) -> CardContent:  # fmt: skip
    return CardContent(kind="favorite_track", heading=heading, period=period, name=name, notes=tuple(notes),
                       lead=Entry(title=title, detail=artists, picture=picture), backdrop=picture,
                       facts=_numbers(plays, listened_ms))  # fmt: skip


def favorite_artist(*, artist: str, period: str = "", name: str = "", plays: int | None = None,
                    listened_ms: int | None = None, tracks: int | None = None, picture: str | None = None,
                    heading: str = "Favorite artist", notes: Sequence[str] = ()) -> CardContent:  # fmt: skip
    """``tracks``: how many different ones by them were heard."""
    different = (
        Fact(value=format_value(tracks), label="track" if tracks == 1 else "tracks")
        if tracks is not None
        else None
    )
    return CardContent(kind="favorite_artist", heading=heading, period=period, name=name, notes=tuple(notes),
                       lead=Entry(title=artist, picture=picture), backdrop=picture,
                       facts=_numbers(plays, listened_ms, different))  # fmt: skip


def _top(
    kind: Literal["top_tracks", "top_artists"], rows: Sequence[Mapping[str, Any]], unit: str, **rest: Any
) -> CardContent:
    values = [float(r["value"]) if r.get("value") is not None else None for r in rows[:10]]
    most = max((v for v in values if v is not None), default=0) or 1
    entries = tuple(
        Entry(title=r["title"], detail=r.get("detail") or "", picture=r.get("picture"),
              part=min(1.0, max(0.0, v / most)) if v is not None else None,
              value=plural(v, "play") if unit == "plays" and v is not None else format_value(v, unit))
        for r, v in zip(rows, values, strict=False)
    )  # fmt: skip
    return CardContent(
        kind=kind, entries=entries, backdrop=next((e.picture for e in entries if e.picture), None), **rest
    )


def top_tracks(rows: Sequence[Mapping[str, Any]], *, unit: str = "plays", period: str = "", name: str = "",
               heading: str = "Top tracks", notes: Sequence[str] = ()) -> CardContent:  # fmt: skip
    """``rows``: up to ten of ``{"title", "detail" (the artists), "value", "picture"}``, the first one on top."""
    return _top("top_tracks", rows, unit, heading=heading, period=period, name=name, notes=tuple(notes))


def top_artists(rows: Sequence[Mapping[str, Any]], *, unit: str = "plays", period: str = "", name: str = "",
                heading: str = "Top artists", notes: Sequence[str] = ()) -> CardContent:  # fmt: skip
    """``rows``: up to ten of ``{"title", "value", "picture"}``."""
    return _top("top_artists", rows, unit, heading=heading, period=period, name=name, notes=tuple(notes))


def listening_time(*, listened_ms: int, period: str = "", name: str = "", plays: int | None = None,
                   tracks: int | None = None, artists: int | None = None, trend: ChartSpec | None = None,
                   heading: str = "Listening time", notes: Sequence[str] = ()) -> CardContent:  # fmt: skip
    """``trend``: a line, area or bar chart of the period (optional)."""
    facts = [Fact(value=format_value(n), label=one if n == 1 else one + "s")
             for n, one in ((plays, "play"), (tracks, "track"), (artists, "artist")) if n is not None]  # fmt: skip
    return CardContent(kind="listening_time", heading=heading, period=period, name=name, chart=trend, notes=tuple(notes),
                       number=Fact(value=listening(listened_ms), label="of music"), facts=tuple(facts))  # fmt: skip


def genre_distribution(chart: ChartSpec, *, period: str = "", name: str = "", heading: str = "Genres",
                       notes: Sequence[str] = ()) -> CardContent:  # fmt: skip
    """``chart``: a donut or a list of the genres' plays or time."""
    return CardContent(
        kind="genres", heading=heading, period=period, name=name, chart=chart, notes=tuple(notes)
    )


def heatmap(chart: ChartSpec, *, period: str = "", name: str = "", heading: str = "When I listen",
            facts: Sequence[Fact] = (), notes: Sequence[str] = ()) -> CardContent:  # fmt: skip
    """``chart``: a heatmap of hours and weekdays, or a calendar."""
    return CardContent(kind="heatmap", heading=heading, period=period, name=name, chart=chart, facts=tuple(facts),
                       notes=tuple(notes))  # fmt: skip


def discovery(*, tracks: int | None, artists: int | None = None, albums: int | None = None, genres: int | None = None,
              period: str = "", name: str = "", found: Entry | None = None, heading: str = "New to me",
              notes: Sequence[str] = ()) -> CardContent:  # fmt: skip
    """What was heard for the first time. ``found``: one of them, shown with its picture."""
    counts = [Fact(value=format_value(n), label=f"new {one}" if n == 1 else f"new {one}s")
              for n, one in ((tracks, "track"), (artists, "artist"), (albums, "album"), (genres, "genre")) if n is not None]  # fmt: skip
    return CardContent(kind="discovery", heading=heading, period=period, name=name, number=counts[0] if counts else None,
                       facts=tuple(counts[1:]), lead=found, backdrop=found.picture if found else None,
                       notes=tuple(notes))  # fmt: skip


def achievement(*, title: str, reached: str, detail: str = "", name: str = "", picture: str | None = None,
                heading: str = "Milestone", notes: Sequence[str] = ()) -> CardContent:  # fmt: skip
    """``title``: what was reached ("1,000 plays"); ``reached``: when, as text."""
    return CardContent(kind="achievement", heading=heading, period=reached, name=name, notes=tuple(notes), backdrop=picture,
                       lead=Entry(title=title, detail=detail, picture=picture))  # fmt: skip


def taste_profile(*, genres: Sequence[tuple[str, float]], facts: Sequence[Fact] = (), period: str = "", name: str = "",
                  heading: str = "My taste", notes: Sequence[str] = ()) -> CardContent:  # fmt: skip
    """``genres``: up to six names with their share (0 to 1), largest first. ``facts``: tempo, decade and the like."""
    most = max((part for _, part in genres), default=0) or 1
    return CardContent(kind="taste_profile", heading=heading, period=period, name=name, facts=tuple(facts), notes=tuple(notes),
                       entries=tuple(Entry(title=g, value=format_value(part, "share"), part=min(1.0, max(0.0, part / most)))
                                     for g, part in genres[:6]))  # fmt: skip


def blend_numbers(*, blend: str, facts: Sequence[Fact], match: float | None = None, period: str = "", name: str = "",
                  picture: str | None = None, heading: str = "Our Blend", notes: Sequence[str] = ()) -> CardContent:  # fmt: skip
    """Numbers of a Blend, for the people who take part. ``match``: their musical compatibility (0 to 1), if they have
    one. The others' names belong here only when they agreed."""
    number = Fact(value=format_value(match, "share"), label="match") if match is not None else None
    return CardContent(kind="blend", heading=heading, period=period, name=name, facts=tuple(facts), number=number,
                       lead=Entry(title=blend, picture=picture), backdrop=picture, notes=tuple(notes))  # fmt: skip


def digest(design: CardDesign, content: CardContent, *, fonts: FontSet | None = None) -> str:
    """Whether a stored picture is still the right one: changes with what is drawn, the names of its pictures and the
    fonts (a name that couldn't be drawn is drawn after somebody adds a font for it)."""
    shown = {
        "design": design.model_dump(mode="json"),
        "content": content.model_dump(mode="json"),
        "renderer": RENDERER,
        "fonts": (fonts or font_set()).key,
    }
    return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()


# --- drawing -------------------------------------------------------------------------------------------------------------

_SCALE = {"story": 1.0, "square": 0.86, "wide": 0.66}  # of the writing
_PAD = {"story": 88.0, "square": 76.0, "wide": 56.0}


def draw(design: CardDesign, content: CardContent, pictures: Mapping[str, bytes | Image.Image | None] | None = None, *,
         fonts: FontSet | None = None) -> Scene:  # fmt: skip
    """The card. ``pictures``: image files by the names in the content (:meth:`CardContent.picture_names`); without one
    the words take its place. Write it with ``.png(scale)`` or ``.svg()``."""
    found: dict[str, Image.Image | None] = {}
    if design.artwork != "none":
        for name in content.picture_names():
            given = (pictures or {}).get(name)
            found[name] = given if isinstance(given, Image.Image) else picture(given)
    return _Card(design, content, found, fonts).draw()


def _description(content: CardContent, design: CardDesign) -> str:
    """The card in words, for a screen reader."""
    out = [
        p
        for p in (content.name if design.show_name else "", content.period if design.show_period else "")
        if p
    ]
    if content.number:
        out.append(f"{content.number.value} {content.number.label}")
    if content.lead:
        out.append(", ".join(p for p in (content.lead.title, content.lead.detail) if p))
    out += [f"{n}. {', '.join(p for p in (e.title, e.detail) if p)}{': ' + e.value if e.value else ''}"
            for n, e in enumerate(content.entries, 1)]  # fmt: skip
    out += [f"{f.value} {f.label}" for f in content.facts]
    if content.chart:
        out.append(describe(content.chart).rstrip("."))
    return ". ".join([*out, *content.notes]) + "."


@dataclass(slots=True)
class _Sizes:
    """How large the writing is, in the units of the format."""

    heading: float
    period: float
    title: float
    detail: float
    fact: float
    label: float


class _Card:
    def __init__(self, design: CardDesign, content: CardContent, pictures: Mapping[str, Image.Image | None],
                 fonts: FontSet | None) -> None:  # fmt: skip
        self.design, self.content, self.pictures = design, content, pictures
        colors = design.colors
        self.w, self.h = design.size
        self.pad, self.k = _PAD[design.format], _SCALE[design.format]
        self.middle, self.large = design.align == "center", design.layout == "poster"
        k = self.k
        self.sizes = _Sizes(heading=(58 if self.large else 72) * k, period=34 * k, title=(104 if self.large else 72) * k,
                            detail=(46 if self.large else 40) * k, fact=(66 if self.large else 58) * k, label=29 * k)  # fmt: skip
        fill = (
            colors.background[0] if len(colors.background) == 1 else Gradient(colors.background, colors.angle)
        )
        self.scene = Scene(self.w, self.h, background=fill, title=content.heading,
                           description=_description(content, design), fonts=fonts)  # fmt: skip
        behind = _shades(colors)
        cover = pictures.get(content.backdrop) if content.backdrop and design.artwork == "backdrop" else None
        if cover is not None:
            self.scene.picture(0, 0, self.w, self.h, cover, blur=True)
            part, behind = _scrim(colors, behind)
            self.scene.rect(0, 0, self.w, self.h, fill, opacity=part)
        self.behind = behind
        back, text = mix(colors.background[0], colors.background[-1], 0.5), colors.text
        light = contrast(back, "#000000") > contrast(back, "#ffffff")
        accent = readable(colors.accent, behind, 3)
        self.theme = Theme(
            key="card", background=back, text=text, surface=mix(back, text, 0.09 if light else 0.15), muted=self._muted(),
            grid=mix(back, text, 0.14), axis=mix(back, text, 0.36), accent=accent,
            other=readable(mix(back, text, 0.5), behind, 3), flat=cover is None and len(colors.background) == 1,
            series=series_from(accent, (LIGHT if light else DARK).series, behind),
        )  # fmt: skip

    def _muted(self) -> str:
        """Quieter than the text, as far as it can still be read everywhere on the card."""
        text = self.design.colors.text
        for part in (0.36, 0.3, 0.24, 0.18, 0.12, 0.06):
            shade = mix(text, self.design.colors.background[-1], part)
            if worst(shade, self.behind) >= 4.5:
                return shade
        return text

    # - parts -

    def _text(self, box: Box, y: float, value: str, size: float, *, color: str | None = None, weight: int = REGULAR,
              lines: int = 1, leading: float = 1.15) -> float:  # fmt: skip
        """Text in a column, on the side the design says; returns its last baseline."""
        x = box.x + box.w / 2 if self.middle else box.x
        return self.scene.text(x, y, value, size, color or self.theme.text, weight=weight,
                               anchor="middle" if self.middle else "start", width=box.w, lines=lines, leading=leading)  # fmt: skip

    def _large(
        self, value: str, width: float, most: float, least: float, lines: int, height: float = 1e9
    ) -> tuple[float, int]:
        """The largest writing in which ``value`` fits into so many lines (and this height): ``(size, lines)``. Words
        aren't broken before it's as small as it may be."""
        size, fonts = most, self.scene.fonts
        words = clean(value).split(" ")
        while size > least:
            found = fonts.wrap(value, size, width, lines + 1, BOLD)
            if (len(found) <= lines and len(found) * size * 1.15 <= height
                    and all(fonts.width(word, size, BOLD) <= width for word in words)):  # fmt: skip
                return size, max(1, len(found))
            size -= max(1.0, most / 40)
        return least, max(1, len(fonts.wrap(value, least, width, lines, BOLD)))

    def _heading(self, box: Box) -> float:
        """The heading, and under it the name and the period; returns where the room below begins."""
        c, d, sizes = self.content, self.design, self.sizes
        size, lines = self._large(c.heading, box.w, sizes.heading, sizes.heading * 0.62, 2)
        y = self._text(box, box.y + size * 0.78, c.heading, size, weight=BOLD, lines=lines)
        below = " · ".join(p for p in (c.name if d.show_name else "", c.period if d.show_period else "") if p)
        if below:
            y = self._text(box, y + sizes.period * 1.55, below, sizes.period, color=self.theme.muted)
        return y + sizes.period * 0.35

    def _foot(self, box: Box) -> float:
        """The mark and the notes; returns where the room above ends."""
        size = 26 * max(self.k, 0.75)
        small = size * 0.92
        y = box.bottom - size * 0.2
        notes = " · ".join(self.content.notes)
        left = box.x
        mark = self.scene.measure("Sonara", size, BOLD) + size * 0.95 if self.design.show_mark else 0
        if mark:
            x = box.x + (box.w - mark) / 2 if self.middle else box.x
            self.scene.circle(x + size * 0.32, y - size * 0.35, size * 0.32, self.theme.accent)
            self.scene.text(x + size * 0.95, y, "Sonara", size, self.theme.text, weight=BOLD)
            left += mark + size * 1.2
        beside = not self.middle and self.scene.measure(notes, small) <= box.right - left
        if notes and beside:
            self.scene.text(
                box.right if mark else box.x,
                y,
                notes,
                small,
                self.theme.muted,
                anchor="end" if mark else "start",
            )
        elif notes:
            y -= size * 1.6 if mark else 0
            lines = len(self.scene.fonts.wrap(notes, small, box.w, 2))
            y -= (lines - 1) * small * 1.3
            self._text(box, y, notes, small, color=self.theme.muted, lines=2, leading=1.3)
        return y - size * 2.2 if notes or mark else box.bottom

    def _fact_size(self, width: float) -> float:
        """One size for all numbers, in which the widest of them fits."""
        size = self.sizes.fact
        while size > self.sizes.fact * 0.45 and any(
            self.scene.measure(f.value, size, BOLD) > width for f in self.content.facts
        ):
            size -= 1
        return size

    def _facts(self, box: Box) -> float:
        """The numbers side by side along the bottom; returns where they begin."""
        facts, sizes = self.content.facts, self.sizes
        if not facts:
            return box.bottom
        least = 30 * self.k
        size = self._fact_size((box.w - least * (len(facts) - 1)) / len(facts))
        wide = [
            max(self.scene.measure(f.value, size, BOLD), self.scene.measure(f.label, sizes.label))
            for f in facts
        ]
        space = max(0.0, box.w - sum(wide)) / len(facts)  # the same between all of them, however long each is
        if space < least:
            wide, space = [(box.w - least * len(facts)) / len(facts)] * len(facts), least
        y, x = box.bottom - sizes.label * 0.25, box.x
        for fact, w in zip(facts, wide, strict=True):
            place = Box(x, 0, w + (space if self.middle else least * 0.5), 0)
            self._text(place, y - sizes.label * 1.4, fact.value, size, weight=BOLD)
            self._text(place, y, fact.label, sizes.label, color=self.theme.muted)
            x += w + space
        return y - sizes.label * 1.4 - size * 0.8

    def _facts_down(self, box: Box, *, bottom: bool) -> None:
        """The numbers one over the other in a narrow column, from its top or at its bottom."""
        facts, sizes = self.content.facts, self.sizes
        size = self._fact_size(box.w)
        high = size * 0.75 + sizes.label * 1.4
        step = high + 34 * self.k
        shown = [f for n, f in enumerate(facts) if (n + 1) * step - 34 * self.k <= box.h]
        y = (
            box.bottom - sizes.label * 0.25 - (len(shown) - 1) * step - sizes.label * 1.4
            if bottom
            else box.y + size * 0.75
        )
        for n, fact in enumerate(shown):
            self._text(box, y + n * step, fact.value, size, weight=BOLD)
            self._text(box, y + n * step + sizes.label * 1.4, fact.label, sizes.label, color=self.theme.muted)

    def _tile(self, name: str | None, x: float, y: float, side: float) -> bool:
        return self.scene.picture(
            x, y, side, side, self.pictures.get(name) if name else None, radius=side * 0.04
        )

    def _number(self, box: Box, most: float, height: float = 1e9) -> float:
        """The one number the card is about; returns the baseline of the words under it."""
        number = self.content.number
        assert number is not None
        size, _ = self._large(number.value, box.w, most, most * 0.25, 1, height)
        y = self._text(box, box.y + size * 0.75, number.value, size, weight=BOLD)
        return self._text(
            box,
            y + size * 0.15 + self.sizes.detail * 1.4,
            number.label,
            self.sizes.detail,
            color=self.theme.muted,
        )

    # - the card -

    def draw(self) -> Scene:
        c, k = self.content, self.k
        box = Box(self.pad, self.pad, self.w - 2 * self.pad, self.h - 2 * self.pad)
        if c.lead and self.pictures.get(c.lead.picture or ""):
            (self._picture_beside if self.design.format == "wide" else self._picture_above)(box, c.lead)
        elif self.design.format == "wide" and (c.entries or c.chart):
            self._two_columns(box)
        else:
            top, bottom = self._heading(box) + 48 * k, self._foot(box)
            room = Box(box.x, top, box.w, bottom - top)
            if c.lead and not c.entries:
                self._words(room, c.lead)
            else:
                self._body(room)
        return self.scene

    def _picture_beside(self, box: Box, lead: Entry) -> None:
        self._tile(lead.picture, box.x, box.y, box.h)
        right = Box(box.x + box.h + 52, box.y, box.w - box.h - 52, box.h)
        top, bottom = self._heading(right) + 44 * self.k, self._foot(right)
        self._words(Box(right.x, top, right.w, bottom - top), lead)

    def _picture_above(self, box: Box, lead: Entry) -> None:
        k, sizes, c = self.k, self.sizes, self.content
        top, bottom = self._heading(box) + 44 * k, self._foot(box)
        size, lines = self._large(lead.title, box.w, sizes.title, sizes.title * 0.6, 2)
        below = size * (0.9 + 1.15 * (lines - 1)) + (sizes.detail * 1.5 if lead.detail else 0) + 44 * k
        # a square has no room under the picture: the numbers go beside it
        beside = self.design.format == "square" and not self.middle and bool(c.facts or c.number)
        facts_top = bottom if beside else self._facts(Box(box.x, top, box.w, bottom - top))
        if c.number and not beside:
            below += sizes.title * 1.3
        side = min(box.w, facts_top - (48 * k if facts_top < bottom else 0) - top - below)
        x = box.x + (box.w - side) / 2 if self.middle else box.x
        self._tile(lead.picture, x, top, side)
        if beside:
            right = Box(x + side + 52, top, box.right - x - side - 52, side)
            if c.number:
                y = self._number(right, 150 * k)
                right = Box(right.x, y + 44 * k, right.w, right.bottom - y - 44 * k)
            self._facts_down(right, bottom=False)
        y = top + side + 44 * k + size * 0.78
        if c.number and not beside:
            y = (
                self._text(box, y, f"{c.number.value} {c.number.label}", sizes.title, weight=BOLD)
                + sizes.title * 0.35
                + size
            )
        y = self._text(box, y, lead.title, size, weight=BOLD, lines=lines)
        if lead.detail:
            self._text(box, y + sizes.detail * 1.45, lead.detail, sizes.detail, color=self.theme.muted)

    def _words(self, box: Box, lead: Entry) -> None:
        """The title and what belongs to it, as large as there is room for."""
        k, sizes = self.k, self.sizes
        alone = not self.pictures.get(lead.picture or "")
        most = {"story": 190, "square": 150, "wide": 104}[self.design.format] if alone else sizes.title
        most *= 1 if self.large or not alone else 0.8
        bottom = self._facts(box)
        bottom -= 52 * k if bottom < box.bottom else 0
        if self.content.number:
            y = self._number(box, most, (bottom - box.y) * 0.4)
            box = Box(box.x, y + 52 * k, box.w, box.bottom - y - 52 * k)
            most *= 0.7
        room = bottom - box.y - (sizes.detail * 1.7 if lead.detail else 0)
        size, lines = self._large(
            lead.title,
            box.w,
            most,
            min(most, 34 * k),
            5 if self.design.format == "story" else 3,
            max(room, 1),
        )
        if alone and not self.content.number:  # few words in much room stand a little above its middle
            box = Box(box.x, box.y + max(0.0, room - size * 1.15 * lines) * 0.4, box.w, box.h)
        y = self._text(box, box.y + size * 0.78, lead.title, size, weight=BOLD, lines=lines)
        if lead.detail:
            self._text(
                box, y + size * 0.2 + sizes.detail * 1.3, lead.detail, sizes.detail, color=self.theme.muted
            )

    def _two_columns(self, box: Box) -> None:
        """Wide: the heading and numbers on the left, rows or a chart on the right."""
        c, k = self.content, self.k
        left = Box(box.x, box.y, box.w * 0.34, box.h)
        right = Box(box.x + box.w * 0.34 + 60, box.y, box.w * 0.66 - 60, box.h)
        top, bottom = self._heading(left) + 52 * k, self._foot(left)
        if c.number:
            top = self._number(Box(left.x, top, left.w, 0), 128 * k) + 40 * k
        self._facts_down(Box(left.x, top, left.w, bottom - top), bottom=True)
        if c.entries:
            self._rows(right)
        elif c.chart:
            self._chart(right, c.chart)

    def _body(self, box: Box) -> None:
        c, k = self.content, self.k
        bottom = self._facts(box)
        bottom -= 48 * k if bottom < box.bottom else 0
        if c.number:
            more = c.chart or c.entries
            size, _ = self._large(c.number.value, box.w, 196 * k, 49 * k, 1)
            if not more:
                box = Box(
                    box.x,
                    box.y + max(0.0, bottom - box.y - size - self.sizes.detail * 1.5) * 0.4,
                    box.w,
                    box.h,
                )
            top = self._number(box, 196 * k, box.h * 0.5) + 56 * k
            box = Box(box.x, top, box.w, box.bottom - top)
        room = Box(box.x, box.y, box.w, bottom - box.y)
        if c.entries:
            self._rows(room)
        elif c.chart and room.h > 60:
            self._chart(room, c.chart)

    def _chart(self, box: Box, spec: ChartSpec) -> None:
        u = {"story": 2.3, "square": 1.95, "wide": 1.4}[self.design.format]
        draw_chart(self.scene, spec, box, theme=self.theme, u=u, pictures=self.pictures, head=False)

    def _rows(self, box: Box) -> None:
        """A ranking: number, picture, title, value, and a bar that compares them."""
        entries, theme, k = self.content.entries, self.theme, self.k
        pictured = any(self.pictures.get(e.picture or "") for e in entries)
        ranked = self.content.kind in ("top_tracks", "top_artists")
        # two lines for each: the title has the first one to itself
        detailed = any(e.detail for e in entries) or (pictured and self.design.format == "story")
        least = {"story": 84, "square": 72, "wide": 72}[self.design.format] - (0 if detailed else 14)
        shown = min(len(entries), max(1, int(box.h / least)))
        high = min(box.h / shown, (250 if pictured else 200 if detailed else 190) * k)
        size = min(50 * k, high * (0.3 if detailed else 0.38))
        small = size * 0.76
        side = high * 0.76 if pictured else 0
        number = self.scene.measure(str(shown), size, BOLD) + size * 0.75 if ranked else 0
        left = box.x + number + (side + size * 0.75 if side else 0)
        thick = max(5.0, 8 * k)
        for n, e in enumerate(entries[:shown]):
            top = box.y + n * high
            # the words and the bar under them, together as high as the picture
            block = size * 0.75 + (small * 1.45 if detailed else 0) + size * 0.55 + thick
            first = top + (max(0.0, side - block) / 2 if side else 0) + size * 0.75
            bar = first + (small * 1.45 if detailed else 0) + size * 0.55
            if ranked:
                self.scene.text(
                    box.x + number - size * 0.75, first, n + 1, size, theme.muted, weight=BOLD, anchor="end"
                )
            if side and not self._tile(e.picture, box.x + number, top, side):
                self.scene.rect(box.x + number, top, side, side, theme.surface, radius=side * 0.04)
            whole = box.right - left
            rest = whole - (self.scene.measure(e.value, small) + size * 0.8 if e.value else 0)
            self.scene.text(
                left, first, e.title, size, theme.text, weight=BOLD, width=whole if detailed else rest
            )
            if e.detail:
                self.scene.text(left, first + small * 1.45, e.detail, small, theme.muted, width=rest)
            if e.value:
                aside = not detailed or bool(e.detail)
                self.scene.text(box.right if aside else left, first + (small * 1.45 if detailed else 0), e.value, small,
                                theme.text, anchor="end" if aside else "start")  # fmt: skip
            if e.part is not None:
                # the text's color, hardly there: seen on a blurred cover, too
                self.scene.rect(left, bar, whole, thick, theme.text, radius=thick / 2, opacity=0.16)
                if e.part > 0:
                    self.scene.rect(
                        left,
                        bar,
                        max(thick, e.part * (box.right - left)),
                        thick,
                        theme.accent,
                        radius=thick / 2,
                    )


def _scrim(colors: CardColors, behind: Sequence[str]) -> tuple[float, tuple[str, ...]]:
    """How much of a blurred cover the background color covers, so that the text can be read whatever the cover looks like:
    ``(0 to 1, the darkest and lightest colors that are left)``."""
    part = 0.62
    while True:
        left = tuple(mix(end, c, part) for c in behind for end in ("#000000", "#ffffff"))
        if worst(colors.text, left) >= 4.5 or part >= 0.96:
            return part, left
        part = round(part + 0.02, 2)
