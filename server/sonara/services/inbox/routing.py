"""Where an inbox file goes: the destination library (routing rules) and the folder template."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sonara.services.library import organize
from sonara.services.library.text import fold
from sonara.services.versions.detect import template_fields

if TYPE_CHECKING:
    from sonara.services.settings import InboxRule, InboxSettings

VARIOUS = {"various artists", "various", "va"}


@dataclass(slots=True)
class Facts:
    """What routing and templates look at for one file."""

    title: str
    artists: list[str] = field(default_factory=list)
    album_artists: list[str] = field(default_factory=list)
    album: str | None = None
    track: int | None = None
    track_total: int | None = None
    disc: int | None = None
    disc_total: int | None = None
    year: int | None = None
    genres: list[str] = field(default_factory=list)
    language: str | None = None
    codec: str = ""
    bitrate: int | None = None
    lossless: bool = False
    compilation: bool = False
    album_type: str | None = None
    recording_id: str | None = None
    identified: bool = True

    @property
    def version_types(self) -> list[str]:
        """Version types written in the title ("nightcore", "cover"…), for routing rules."""
        from sonara.services.versions.detect import parse

        return sorted(parse(self.title).slugs - {"original"})

    @property
    def various(self) -> bool:
        return any(fold(a) in VARIOUS for a in self.album_artists)

    @property
    def soundtrack(self) -> bool:
        return self.album_type == "soundtrack" or any("soundtrack" in fold(g) for g in self.genres)

    @property
    def single(self) -> bool:
        return self.album_type == "single" or not self.album or (self.track_total or 0) == 1

    @property
    def multi_disc(self) -> bool:
        return (self.disc_total or 0) > 1 or (self.disc or 0) > 1

    def value(self, name: str) -> list[str]:
        """The values a routing rule compares (lower-case)."""
        mapping: dict[str, Any] = {
            "codec": [self.codec], "lossless": ["true" if self.lossless else "false"], "genre": self.genres,
            "language": [self.language or ""], "album_type": [self.album_type or ("single" if self.single else "album")],
            "artist": self.artists, "album_artist": self.album_artists or self.artists,
            "compilation": ["true" if self.compilation or self.various else "false"],
            "soundtrack": ["true" if self.soundtrack else "false"],
            "version_type": self.version_types or ["original"],
        }  # fmt: skip
        return [fold(str(v)) for v in mapping.get(name, []) if v is not None]


def matches(rule: InboxRule, facts: Facts) -> bool:
    values = facts.value(rule.field)
    wanted = fold(rule.value)
    if rule.operator == "contains":
        return any(wanted in v for v in values)
    if rule.operator == "in":
        options = {fold(o) for o in rule.value.split(",") if o.strip()}
        return any(v in options for v in values)
    return wanted in values


def destination_root_id(cfg: InboxSettings, facts: Facts) -> tuple[uuid.UUID | None, str | None]:
    """(library id, rule name) — the first matching rule by priority, else the default library."""
    for rule in sorted(cfg.rules, key=lambda r: (r.priority, r.name)):
        if matches(rule, facts):
            try:
                return uuid.UUID(rule.root_id), rule.name
            except ValueError:
                continue
    if cfg.default_root_id:
        try:
            return uuid.UUID(cfg.default_root_id), None
        except ValueError:
            return None, None
    return None, None


def template_for(cfg: InboxSettings, facts: Facts) -> tuple[str, str]:
    """(template kind, template) — the first conditional template that applies, else the default."""
    templates = cfg.templates
    candidates = [
        ("unidentified", templates.unidentified, not facts.identified),
        ("soundtrack", templates.soundtrack, facts.soundtrack),
        ("various_artists", templates.various_artists, facts.various),
        ("compilation", templates.compilation, facts.compilation or facts.various),
        ("multi_disc", templates.multi_disc, facts.multi_disc),
        ("single", templates.single, facts.single),
    ]
    for kind, template, applies in candidates:
        if applies and template:
            return kind, template
    return "default", templates.default


def render(template: str, facts: Facts, extension: str, *, added: str) -> str:
    artist = ", ".join(facts.artists) if facts.artists else None
    values = organize.template_values(
        artist=artist, album_artist=(facts.album_artists[0] if facts.album_artists else None) or artist, album=facts.album, title=facts.title,
        year=facts.year, disc=facts.disc, total_discs=facts.disc_total, track=facts.track,
        genre=facts.genres[0] if facts.genres else None, recording_id=facts.recording_id, language=facts.language,
        codec=facts.codec, bitrate=facts.bitrate, source="inbox", date_added=added,
        versions=template_fields(facts.title, facts.artists),
    )  # fmt: skip
    return organize.render(template, values, extension)
