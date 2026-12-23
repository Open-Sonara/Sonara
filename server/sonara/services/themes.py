"""Themes: data packages, never code.

A theme (``theme.json``) gives the twelve color tokens for dark and/or light mode (plus optional tokens for the
sidebar, player, side panel, glow and waveform), a corner radius, one of the fonts the web app ships (``system``,
``serif``, ``mono``, ``rounded``), optional images (preview, and backgrounds for the page, sidebar, player, side panel
and sign-in page; https, with SHA-256 checksums, at most 2 MB, checked as images and stored as artwork) and
``components``: which built-in variant each part of the interface uses (seek bar, player bar, Now Playing, sidebar,
cards, buttons, track rows, headers, page background, typography, effects, icons). Parts may also use a custom
component of a module the theme ``requires`` (Phase 26); themes can suggest templates. Stylesheets and scripts are
never accepted, so a theme can't break the interface or load anything from elsewhere.

Every palette is contrast-checked (WCAG): text on the background and on surfaces at least 4.5:1, muted text at least
3:1, text on accent-colored controls at least 4.5:1, and the accent against the background at least 3:1. Themes
that fail are refused; accents below 4.5:1 against the background get a warning (fine for controls, not for small
accent-colored text). Administrators install themes server-wide (from the registry or uploaded); everyone can pick
one in their preferences (``theme_id``).
"""

from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.models import Theme, User
from sonara.services.modules import manifest as mf

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
FONTS = ("system", "serif", "mono", "rounded")
AREAS = ("main", "sidebar", "player", "panel", "login")  # where background images go ("background" = main)
# "<module id>:<component id>": a custom component (MODULES.md) of a module the theme requires
COMPONENT_REF = r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+:[a-z0-9][a-z0-9_.-]{0,39}$"
# a preset that comes with Sonara, or the package id of a template (Phase 44)
VISUALIZER_PRESET = r"^(?:builtin:[a-z0-9][a-z0-9_-]{0,39}|[a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)+)$"
VISUALIZER_SINCE = (1, 16, 0)
HIDDEN_SCROLLBARS_SINCE = (1, 16, 1)  # effects.scrollbars "hidden"
MAX_IMAGE_BYTES = 2 * 1024 * 1024
# (foreground token, background token, minimum ratio)
CHECKS: tuple[tuple[str, str, float], ...] = (
    ("text", "background", 4.5),
    ("text", "surface", 4.5),
    ("text", "surface_alt", 4.5),
    ("text_muted", "background", 3.0),
    ("accent_text", "accent", 4.5),
    ("accent", "background", 3.0),
    ("focus", "background", 3.0),
)
# Checked only when the theme sets the optional token (and the area's background, when it has one).
OPTIONAL_CHECKS: tuple[tuple[str, str, float], ...] = (
    ("text", "sidebar", 4.5),
    ("text", "player", 4.5),
    ("text", "panel", 4.5),
    ("waveform_played", "player", 3.0),
)
OPTIONAL_TOKENS = ("sidebar", "player", "panel", "glow", "waveform_played", "waveform_rest")


def _luminance(color: str) -> float:
    value = int(color[1:], 16)

    def channel(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (value >> 16) & 255, (value >> 8) & 255, value & 255
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return round((la + 0.05) / (lb + 0.05), 2)


class Colors(BaseModel):
    model_config = ConfigDict(extra="forbid")

    background: str
    surface: str
    surface_alt: str
    text: str
    text_muted: str
    accent: str
    accent_text: str
    border: str
    danger: str
    success: str
    warning: str
    focus: str
    # optional: areas with their own background, the glow color, and the waveform seek bar's two tones
    sidebar: str | None = None
    player: str | None = None
    panel: str | None = None
    glow: str | None = None
    waveform_played: str | None = None
    waveform_rest: str | None = None

    @field_validator("*")
    @classmethod
    def _hex(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not HEX.fullmatch(value):
            raise ValueError("a #rrggbb color")
        return value.lower()


class ThemeImage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(pattern=r"^https://\S{4,500}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    # backgrounds only: how the image covers its area, and how strongly it shows over the area's color
    fit: Literal["cover", "top", "tile", "contain"] = "top"
    opacity: float = Field(default=1.0, ge=0.05, le=1.0)


class ThemeImages(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview: ThemeImage | None = None
    background: ThemeImage | None = None  # the page (main content area)
    sidebar: ThemeImage | None = None
    player: ThemeImage | None = None
    panel: ThemeImage | None = None  # the right-hand panel (Now Playing, queue, lyrics...)
    login: ThemeImage | None = None  # the sign-in page


# --- components: which built-in variant each part uses ------------------------------------------------------


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SeekBar(_Part):
    # plain: a slim line like most players (Sonara's default); waveform and the others are a theme's choice
    style: Literal["plain", "thin", "waveform", "mirrored", "dots", "module"] = "plain"
    bars: int = Field(default=100, ge=40, le=160)  # waveform, mirrored and dots
    gap: int = Field(default=1, ge=0, le=4)  # pixels between bars
    rounded: bool = True
    component: str | None = Field(default=None, pattern=COMPONENT_REF)  # style "module": a seek_bar component
    fallback: Literal["plain", "thin", "waveform", "mirrored", "dots"] = "plain"  # no waveform / no component

    @model_validator(mode="after")
    def _module(self) -> SeekBar:
        if (self.style == "module") != (self.component is not None):
            raise ValueError('style "module" goes with a component, and a component with style "module"')
        return self


class PlayerBar(_Part):
    layout: Literal["standard", "centered", "compact", "floating"] = "standard"
    artwork: Literal["square", "rounded", "circle", "hidden"] = "rounded"
    background: Literal["solid", "blur", "transparent"] = "solid"


class NowPlaying(_Part):
    artwork: Literal["square", "rounded", "circle", "vinyl"] = "rounded"
    chips: bool = True  # format, quality and genre chips under the title
    background: Literal["none", "artwork_blur", "glow"] = "none"
    artwork_component: str | None = Field(default=None, pattern=COMPONENT_REF)  # an artwork component
    visualizer: str | None = Field(default=None, pattern=COMPONENT_REF)  # a visualizer component
    # Phase 44 (Sonara Visualizer): what its pictures begin with, until the person chose something of their own. The
    # preset: one that comes with Sonara (builtin:aurora), or the id of a visualizer_preset template in ``suggests``
    visualizer_preset: str | None = Field(default=None, max_length=64, pattern=VISUALIZER_PRESET)
    visualizer_palette: Literal["preset", "artwork", "theme"] | None = None
    visualizer_transition: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,39}$")


class Sidebar(_Part):
    style: Literal["solid", "transparent", "glass"] = "solid"
    active: Literal["pill", "bar", "tint"] = "tint"
    icons: bool = True


class Cards(_Part):
    artwork_radius: int | None = Field(default=None, ge=0, le=48)  # None: the theme's radius
    artists: Literal["circle", "rounded", "square"] = "circle"
    shadow: Literal["none", "soft", "glow"] = "none"
    hover: Literal["none", "lift", "glow", "zoom"] = "lift"
    titles: Literal["below", "overlay"] = "below"


class Buttons(_Part):
    shape: Literal["pill", "rounded", "square"] = "rounded"
    style: Literal["solid", "soft", "outline"] = "solid"


class TrackRows(_Part):
    striped: bool = False
    artwork: bool = True
    numbers: bool = True
    hover: Literal["tint", "outline"] = "tint"


class Headers(_Part):
    style: Literal["plain", "gradient", "artwork_blur", "glow"] = "plain"


class Background(_Part):
    style: Literal["solid", "gradient", "glow", "image"] = "solid"  # gradient: background -> glow token
    gradient_angle: int = Field(default=180, ge=0, le=360)
    component: str | None = Field(default=None, pattern=COMPONENT_REF)  # an animated background component


class Typography(_Part):
    heading_font: Literal["system", "serif", "mono", "rounded"] | None = None  # None: the theme's font
    scale: float = Field(default=1.0, ge=0.85, le=1.25)
    heading_weight: Literal[400, 500, 600, 700, 800] | None = None  # None: Sonara's own weight
    letter_spacing: Literal["tight", "normal", "wide"] = "normal"
    uppercase_labels: bool = False


class Effects(_Part):
    glow: Literal["none", "soft", "strong"] = "none"
    blur: bool = False  # frosted panels and menus
    motion: Literal["full", "reduced", "none"] = "full"  # people's reduced-motion setting always wins
    borders: Literal["none", "subtle", "strong"] = "subtle"
    # hidden (from 1.16.1): no scrollbar shown; everything still scrolls
    scrollbars: Literal["thin", "default", "hidden"] = "default"


class Icons(_Part):
    stroke: Literal["thin", "regular", "bold"] = "regular"


class Components(_Part):
    seek_bar: SeekBar = Field(default_factory=SeekBar)
    player_bar: PlayerBar = Field(default_factory=PlayerBar)
    now_playing: NowPlaying = Field(default_factory=NowPlaying)
    sidebar: Sidebar = Field(default_factory=Sidebar)
    cards: Cards = Field(default_factory=Cards)
    buttons: Buttons = Field(default_factory=Buttons)
    track_rows: TrackRows = Field(default_factory=TrackRows)
    headers: Headers = Field(default_factory=Headers)
    background: Background = Field(default_factory=Background)
    typography: Typography = Field(default_factory=Typography)
    effects: Effects = Field(default_factory=Effects)
    icons: Icons = Field(default_factory=Icons)

    def refs(self) -> list[tuple[str, str]]:
        """(where, "<module>:<component>") for every custom component the theme uses."""
        found = [("seek_bar", self.seek_bar.component),
                 ("now_playing.artwork_component", self.now_playing.artwork_component),
                 ("now_playing.visualizer", self.now_playing.visualizer), ("background", self.background.component)]  # fmt: skip
        return [(where, ref) for where, ref in found if ref]


DEFAULT_COMPONENTS = Components().model_dump(mode="json")
# The custom-component target each theme field takes (MODULES.md, frontend.components[].target).
REF_TARGETS = {"seek_bar": "seek_bar", "now_playing.artwork_component": "artwork",
               "now_playing.visualizer": "visualizer", "background": "background"}  # fmt: skip


class Requirement(_Part):
    type: Literal["module"] = "module"
    id: str = Field(max_length=64)
    minimum_version: str | None = Field(default=None, max_length=32)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not mf.ID.fullmatch(value):
            raise ValueError("a module id like io.github.someone.visualizer")
        return value

    @field_validator("minimum_version")
    @classmethod
    def _version(cls, value: str | None) -> str | None:
        if value is not None and not mf.SEMVER.fullmatch(value):
            raise ValueError("a version like 1.2.3")
        return value


class Suggestion(_Part):
    type: Literal["template"] = "template"
    id: str = Field(max_length=64)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not mf.ID.fullmatch(value):
            raise ValueError("a template id like io.github.someone.late-night-layout")
        return value


class ThemeManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(max_length=64)
    type: Literal["theme"] = "theme"
    name: str = Field(min_length=1, max_length=60)
    version: str = Field(max_length=32)
    author: str = Field(default="", max_length=200)
    license: str = Field(default="", max_length=64)
    description: str = Field(default="", max_length=500)
    homepage: str | None = Field(default=None, pattern=r"^https://\S{4,500}$")
    sonara_api_version: str = "1"
    minimum_sonara_version: str = "1.0.0"
    maximum_sonara_version: str | None = None
    modes: dict[Literal["dark", "light"], Colors] = Field(min_length=1)
    radius: int = Field(default=10, ge=0, le=24)
    font: Literal["system", "serif", "mono", "rounded"] = "system"
    images: ThemeImages = Field(default_factory=ThemeImages)
    components: Components = Field(default_factory=Components)
    requires: list[Requirement] = Field(
        default_factory=list, max_length=5
    )  # modules installed with the theme
    suggests: list[Suggestion] = Field(default_factory=list, max_length=5)  # templates offered with the theme

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not mf.ID.fullmatch(value):
            raise ValueError("a reverse-DNS style id like io.github.someone.midnight")
        return value

    @field_validator("version", "minimum_sonara_version", "maximum_sonara_version")
    @classmethod
    def _semver(cls, value: str | None) -> str | None:
        if value is not None and not mf.SEMVER.fullmatch(value):
            raise ValueError("a version like 1.2.3")
        return value

    @model_validator(mode="after")
    def _references(self) -> ThemeManifest:
        required = {r.id for r in self.requires}
        if len(required) != len(self.requires):
            raise ValueError("requires lists a module twice")
        for where, ref in self.components.refs():
            if ref.split(":", 1)[0] not in required:
                raise ValueError(f"components.{where} uses a module the theme doesn't list in requires")
        if self.components.background.style == "image" and self.images.background is None:
            raise ValueError('components.background.style "image" needs images.background')
        shown = self.components.now_playing
        preset = shown.visualizer_preset
        if preset and not preset.startswith("builtin:") and preset not in {s.id for s in self.suggests}:
            raise ValueError(
                "components.now_playing.visualizer_preset names a template that isn't in suggests"
            )
        if any((preset, shown.visualizer_palette, shown.visualizer_transition)) and (
            mf.parse_version(self.minimum_sonara_version) < VISUALIZER_SINCE
        ):
            since = ".".join(str(part) for part in VISUALIZER_SINCE)
            raise ValueError(
                f"components.now_playing.visualizer_… need minimum_sonara_version {since} or later"
            )
        if self.components.effects.scrollbars == "hidden" and (
            mf.parse_version(self.minimum_sonara_version) < HIDDEN_SCROLLBARS_SINCE
        ):
            since = ".".join(str(part) for part in HIDDEN_SCROLLBARS_SINCE)
            raise ValueError(
                f'components.effects.scrollbars "hidden" needs minimum_sonara_version {since} or later'
            )
        return self


def report(modes: dict[str, Any]) -> dict[str, Any]:
    """Each mode's contrast checks: failures make a theme unusable; warnings are shown."""
    out: dict[str, Any] = {}
    for mode, colors in modes.items():
        checks = []
        optional = [(fg, bg, m) for fg, bg, m in OPTIONAL_CHECKS if colors.get(fg) and colors.get(bg)]
        if colors.get("waveform_played") and not colors.get("player"):
            optional.append(("waveform_played", "background", 3.0))
        for fg, bg, minimum in (*CHECKS, *optional):
            ratio = contrast(colors[fg], colors[bg])
            checks.append(
                {
                    "foreground": fg,
                    "background": bg,
                    "ratio": ratio,
                    "minimum": minimum,
                    "ok": ratio >= minimum,
                }
            )
        accent = contrast(colors["accent"], colors["background"])
        warnings = ([f"The accent is {accent}:1 against the background: fine for buttons and outlines, too faint for "
                     "small accent-colored text (4.5:1)."] if accent < 4.5 else [])  # fmt: skip
        if colors.get("waveform_rest") and colors.get("waveform_played"):
            behind = colors.get("player") or colors["background"]
            if contrast(colors["waveform_rest"], behind) < 1.5:
                warnings.append(
                    "The unplayed part of the waveform is hard to see against its background (below 1.5:1)."
                )
        out[mode] = {"checks": checks, "ok": all(c["ok"] for c in checks), "warnings": warnings}
    return out


def validate(data: Any) -> ThemeManifest:
    """A theme manifest, validated and contrast-checked; ValidationFailed lists every problem."""
    if not isinstance(data, dict):
        raise ValidationFailed({"theme": ["a JSON object"]})
    if any(key in data for key in ("css", "stylesheet", "script", "javascript", "html")):
        raise ValidationFailed({"theme": ["themes are colors, a radius, a font and images; stylesheets and scripts "
                                          "aren't accepted"]})  # fmt: skip
    try:
        manifest = ThemeManifest.model_validate(data)
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            fields.setdefault("theme." + ".".join(str(p) for p in err["loc"]), []).append(str(err["msg"]))
        raise ValidationFailed(fields) from exc
    problems = mf.requirements(manifest.sonara_api_version, manifest.minimum_sonara_version,
                               manifest.maximum_sonara_version)  # fmt: skip
    if problems:
        raise ValidationFailed({"theme.minimum_sonara_version": problems})
    checks = report({m: c.model_dump(exclude_none=True) for m, c in manifest.modes.items()})
    failing = {f"theme.modes.{mode}": [f"{c['foreground']} on {c['background']} is {c['ratio']}:1 (needs {c['minimum']}:1)"
                                       for c in result["checks"] if not c["ok"]]
               for mode, result in checks.items() if not result["ok"]}  # fmt: skip
    if failing:
        raise ValidationFailed(failing)
    return manifest


def _image(db: Session, image: ThemeImage | None) -> Any:
    """Download a theme image (public https only), check its checksum and store it as artwork."""
    if image is None:
        return None
    import httpx

    from sonara.core import outbound
    from sonara.services.library import artwork as artwork_service

    try:
        _, response = outbound.fetch(image.url, max_bytes=MAX_IMAGE_BYTES, allow_http=False)
    except (outbound.UnsafeDestination, httpx.HTTPError) as exc:
        raise ValidationFailed({"theme.images": [f"{image.url}: {exc}"]}) from exc
    if response.status_code != 200:
        raise ValidationFailed({"theme.images": [f"{image.url} answered HTTP {response.status_code}"]})
    if hashlib.sha256(response.content).hexdigest() != image.sha256:
        raise ValidationFailed({"theme.images": [f"{image.url} doesn't match its checksum"]})
    try:
        return artwork_service.store_image(db, response.content, source="theme").id
    except artwork_service.InvalidImage as exc:
        raise ValidationFailed({"theme.images": [f"{image.url} isn't a usable image"]}) from exc


def install(db: Session, user: User | None, data: Any, *, source: str, official: bool = False,
            manifest_url: str | None = None) -> tuple[Theme, str]:  # fmt: skip
    """Install or replace a theme. Returns the theme and installed|updated."""
    manifest = validate(data)
    theme = db.get(Theme, manifest.id)
    action = "updated" if theme is not None else "installed"
    if (
        theme is not None
        and source == "registry"
        and mf.parse_version(manifest.version) == mf.parse_version(theme.version)
    ):
        raise Conflict(f"Version {theme.version} is already installed.")
    if theme is not None:
        from sonara.services.vault import revisions_config

        revisions_config.capture_theme(db, theme, user)
    preview = _image(db, manifest.images.preview)
    backgrounds: dict[str, Any] = {}
    for area, field in (("main", "background"), ("sidebar", "sidebar"), ("player", "player"), ("panel", "panel"),
                        ("login", "login")):  # fmt: skip
        image = getattr(manifest.images, field)
        if image is not None:
            backgrounds[area] = {
                "artwork_id": str(_image(db, image)),
                "fit": image.fit,
                "opacity": image.opacity,
            }
    if theme is None:
        theme = Theme(id=manifest.id, source=source, modes={})
        db.add(theme)
    theme.name, theme.version, theme.author = manifest.name, manifest.version, manifest.author
    theme.license, theme.description, theme.source = manifest.license, manifest.description, source
    theme.official, theme.manifest_url = official, manifest_url
    theme.modes = {m: c.model_dump(exclude_none=True) for m, c in manifest.modes.items()}
    theme.radius, theme.font = manifest.radius, manifest.font
    theme.preview_artwork_id = preview
    theme.background_artwork_id = (
        uuid.UUID(backgrounds["main"]["artwork_id"]) if "main" in backgrounds else None
    )
    theme.backgrounds = backgrounds
    # exactly what the theme declares, so a later change of Sonara's defaults doesn't change the theme
    theme.components = manifest.components.model_dump(mode="json", exclude_unset=True)
    theme.requires = [r.model_dump(mode="json") for r in manifest.requires]
    theme.suggests = [r.model_dump(mode="json") for r in manifest.suggests]
    theme.installed_by_id = user.id if user else None
    db.flush()
    return theme, action


def components(theme: Theme | None) -> dict[str, Any]:
    """Every part's variant: the theme's choices over Sonara's defaults (``theme`` None: the defaults)."""
    return Components.model_validate(theme.components if theme else {}).model_dump(mode="json")


def requirements(db: Session, theme: Theme) -> list[dict[str, Any]]:
    """The modules a theme requires and whether they're here: enabled, installed (not enabled), outdated, missing."""
    from sonara.models import Module

    out = []
    for req in theme.requires or []:
        module = db.get(Module, req["id"])
        minimum = req.get("minimum_version")
        if module is None:
            state = "missing"
        elif minimum and mf.parse_version(module.version) < mf.parse_version(minimum):
            state = "outdated"
        else:
            state = "enabled" if module.status == "enabled" else "installed"
        out.append({"id": req["id"], "minimum_version": minimum, "status": state,
                    "name": module.name if module else None, "version": module.version if module else None})  # fmt: skip
    return out


def theme_json(theme: Theme, db: Session | None = None) -> dict[str, Any]:
    """A theme for the API; with ``db``, its required modules carry their status here."""
    art = "/api/v1/artwork/{}".format
    backgrounds = {area: {"url": art(b["artwork_id"]), "fit": b.get("fit", "top"), "opacity": b.get("opacity", 1.0)}
                   for area, b in (theme.backgrounds or {}).items()}  # fmt: skip
    if not backgrounds and theme.background_artwork_id:  # installed before Phase 26
        backgrounds["main"] = {"url": art(theme.background_artwork_id), "fit": "top", "opacity": 1.0}
    return {
        "id": theme.id,
        "name": theme.name,
        "version": theme.version,
        "author": theme.author,
        "license": theme.license,
        "description": theme.description,
        "official": theme.official,
        "source": theme.source,
        "enabled": theme.enabled,
        "modes": theme.modes,
        "radius": theme.radius,
        "font": theme.font,
        "components": components(theme),
        "preview_url": art(theme.preview_artwork_id) if theme.preview_artwork_id else None,
        "background_url": backgrounds["main"]["url"] if "main" in backgrounds else None,
        "backgrounds": backgrounds,
        "requires": requirements(db, theme) if db is not None else list(theme.requires or []),
        "suggests": list(theme.suggests or []),
        "contrast": report(theme.modes),
        "installed_at": theme.created_at,
        "updated_at": theme.updated_at,
    }


def list_themes(db: Session, *, include_disabled: bool = False) -> list[Theme]:
    query = select(Theme).order_by(Theme.official.desc(), Theme.name)
    if not include_disabled:
        query = query.where(Theme.enabled.is_(True))
    return list(db.scalars(query))


def get(db: Session, theme_id: str) -> Theme:
    theme = db.get(Theme, theme_id)
    if theme is None:
        raise NotFound("Theme not found.")
    return theme


def usable(db: Session, theme_id: str) -> Theme:
    theme = db.get(Theme, theme_id)
    if theme is None or not theme.enabled:
        raise ValidationFailed({"theme_id": ["that theme isn't installed"]})
    return theme


def schema_document() -> str:
    """The theme format as JSON Schema (``docs/theme-schema-v1.json``), for theme authors' editors and tools.

    uv run python -m sonara.services.themes > ../docs/theme-schema-v1.json
    """
    import json

    schema = ThemeManifest.model_json_schema()
    document = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://raw.githubusercontent.com/Open-Sonara/Sonara/main/docs/theme-schema-v1.json",
        "description": "A Sonara theme (theme.json). Sonara also checks contrast and refuses stylesheets and "
        "scripts; see THEMES.md in Open-Sonara/Sonara-Docs.",
        **schema,
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":  # pragma: no cover
    import sys

    sys.stdout.write(schema_document())
