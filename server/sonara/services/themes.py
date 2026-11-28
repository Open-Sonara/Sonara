"""Themes: data packages, never code.

A theme (``theme.json``) gives the twelve color tokens for dark and/or light mode, a corner radius, one of the fonts
the web app ships (``system``, ``serif``, ``mono``, ``rounded``) and optional preview and background images (https,
with SHA-256 checksums, at most 2 MB, checked as images and stored as artwork). Stylesheets and scripts are never
accepted, so a theme can't break the interface or load anything from elsewhere.

Every palette is contrast-checked (WCAG): text on the background and on surfaces at least 4.5:1, muted text at least
3:1, text on accent-colored controls at least 4.5:1, and the accent against the background at least 3:1. Themes
that fail are refused; accents below 4.5:1 against the background get a warning (fine for controls, not for small
accent-colored text). Administrators install themes server-wide (from the registry or uploaded); everyone can pick
one in their preferences (``theme_id``).
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.models import Theme, User
from sonara.services.modules import manifest as mf

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
FONTS = ("system", "serif", "mono", "rounded")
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

    @field_validator("*")
    @classmethod
    def _hex(cls, value: str) -> str:
        if not isinstance(value, str) or not HEX.fullmatch(value):
            raise ValueError("a #rrggbb color")
        return value.lower()


class ThemeImage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(pattern=r"^https://\S{4,500}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ThemeImages(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview: ThemeImage | None = None
    background: ThemeImage | None = None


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


def report(modes: dict[str, Any]) -> dict[str, Any]:
    """Each mode's contrast checks: failures make a theme unusable; warnings are shown."""
    out: dict[str, Any] = {}
    for mode, colors in modes.items():
        checks = []
        for fg, bg, minimum in CHECKS:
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
    checks = report({m: c.model_dump() for m, c in manifest.modes.items()})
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
    preview = _image(db, manifest.images.preview)
    background = _image(db, manifest.images.background)
    if theme is None:
        theme = Theme(id=manifest.id, source=source, modes={})
        db.add(theme)
    theme.name, theme.version, theme.author = manifest.name, manifest.version, manifest.author
    theme.license, theme.description, theme.source = manifest.license, manifest.description, source
    theme.official, theme.manifest_url = official, manifest_url
    theme.modes = {m: c.model_dump() for m, c in manifest.modes.items()}
    theme.radius, theme.font = manifest.radius, manifest.font
    theme.preview_artwork_id, theme.background_artwork_id = preview, background
    theme.installed_by_id = user.id if user else None
    db.flush()
    return theme, action


def theme_json(theme: Theme) -> dict[str, Any]:
    art = "/api/v1/artwork/{}".format
    return {"id": theme.id, "name": theme.name, "version": theme.version, "author": theme.author, "license": theme.license,
            "description": theme.description, "official": theme.official, "source": theme.source, "enabled": theme.enabled,
            "modes": theme.modes, "radius": theme.radius, "font": theme.font,
            "preview_url": art(theme.preview_artwork_id) if theme.preview_artwork_id else None,
            "background_url": art(theme.background_artwork_id) if theme.background_artwork_id else None,
            "contrast": report(theme.modes), "installed_at": theme.created_at, "updated_at": theme.updated_at}  # fmt: skip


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
