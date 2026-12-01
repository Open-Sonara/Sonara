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
# MusicBrainz secondary release types that describe an album better than its primary type, most telling first
_SECONDARY = ("soundtrack", "compilation", "live", "remix", "dj-mix", "mixtape/street", "demo", "spokenword",
              "interview", "audiobook", "audio drama", "field recording")  # fmt: skip
_PRIMARY = {"album": "album", "single": "single", "ep": "ep", "broadcast": "broadcast", "other": "other"}


def album_type_from(release_types: list[str], *, compilation: bool = False,
                    genres: list[str] | None = None) -> str | None:  # fmt: skip
    """The album type from the file's release type tags (MusicBrainz primary and secondary types), else from its
    compilation flag or a soundtrack genre. None when nothing says (routing then calls it single or album)."""
    types = [fold(t) for t in release_types]
    for name in _SECONDARY:
        if name in types:
            return name
    for name in types:
        if name in _PRIMARY:
            if compilation and name == "album":
                return "compilation"
            return _PRIMARY[name]
    if compilation:
        return "compilation"
    if any("soundtrack" in fold(g) for g in genres or []):
        return "soundtrack"
    return None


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
    # spelling keys of the genres and of their parent genres in the taxonomy (filled by the inbox)
    genre_keys: list[str] = field(default_factory=list)
    language: str | None = None
    codec: str = ""
    bitrate: int | None = None
    lossless: bool = False
    compilation: bool = False
    release_types: list[str] = field(default_factory=list)  # from tags or MusicBrainz, lower-case
    album_type: str | None = None  # album | single | ep | compilation | soundtrack | live | remix | other…
    recording_id: str | None = None
    identified: bool = True
    kind: str = "audio"  # audio | video

    def refresh_album_type(self) -> None:
        self.album_type = album_type_from(
            self.release_types, compilation=self.compilation, genres=self.genres
        )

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
        return (
            self.album_type == "soundtrack"
            or "soundtrack" in self.release_types
            or any("soundtrack" in fold(g) for g in self.genres)
        )

    @property
    def single(self) -> bool:
        return self.album_type == "single" or not self.album or (self.track_total or 0) == 1

    @property
    def multi_disc(self) -> bool:
        return (self.disc_total or 0) > 1 or (self.disc or 0) > 1

    def album_types(self) -> list[str]:
        """Every album type that applies: the derived one (or single/album), then the release type tags."""
        out = [self.album_type or ("single" if self.single else "album")]
        out += [t for t in self.release_types if t not in out]
        if self.soundtrack and "soundtrack" not in out:
            out.append("soundtrack")
        return out

    def value(self, name: str) -> list[str]:
        """The values a routing rule compares (lower-case)."""
        mapping: dict[str, Any] = {
            "codec": [self.codec], "lossless": ["true" if self.lossless else "false"], "genre": self.genres,
            "language": [self.language or ""], "album_type": self.album_types(),
            "artist": self.artists, "album_artist": self.album_artists or self.artists,
            "compilation": ["true" if self.compilation or self.various else "false"],
            "soundtrack": ["true" if self.soundtrack else "false"],
            "version_type": self.version_types or ["original"],
        }  # fmt: skip
        return [fold(str(v)) for v in mapping.get(name, []) if v is not None]


def matches(rule: InboxRule, facts: Facts) -> bool:
    if rule.field == "genre" and rule.operator in ("equals", "in"):
        # By the genre taxonomy: any spelling of a genre ("hip hop", "Hip-Hop"), and a parent genre matches its
        # sub-genres ("Hip-hop" matches "Trap").
        from sonara.services.metadata.genres import genre_key

        spellings = rule.value.split(",") if rule.operator == "in" else [rule.value]
        asked = {genre_key(o) for o in spellings if o.strip()}
        keys = set(facts.genre_keys) or {genre_key(g) for g in facts.genres}
        return bool(asked & keys)
    values = facts.value(rule.field)
    wanted = fold(rule.value)
    if rule.operator == "contains":
        return any(wanted in v for v in values)
    if rule.operator == "in":
        options = {fold(o) for o in rule.value.split(",") if o.strip()}
        return any(v in options for v in values)
    return wanted in values


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def destinations(cfg: InboxSettings, facts: Facts, *,
                 folder_default: str | None = None) -> list[tuple[uuid.UUID, str | None]]:  # fmt: skip
    """Every destination to try, in order: (library id, rule name) for each matching rule by priority, then the
    folder's default library, then the inbox's default library (rule name None). The caller takes the first one
    that can receive files."""
    out: list[tuple[uuid.UUID, str | None]] = []
    for rule in sorted(cfg.rules, key=lambda r: (r.priority, r.name)):
        root_id = _uuid(rule.root_id)
        if root_id is not None and matches(rule, facts):
            out.append((root_id, rule.name))
    for default in (folder_default, cfg.default_root_id):
        root_id = _uuid(default)
        if root_id is not None and all(root_id != r or name is not None for r, name in out):
            out.append((root_id, None))
    return out


def destination_root_id(cfg: InboxSettings, facts: Facts) -> tuple[uuid.UUID | None, str | None]:
    """(library id, rule name) — the first matching rule by priority, else the default library."""
    found = destinations(cfg, facts)
    return found[0] if found else (None, None)


def template_for(
    cfg: InboxSettings, facts: Facts, version_templates: dict[str, str] | None = None
) -> tuple[str, str]:
    """(template kind, template) — the first conditional template that applies, else the default.

    ``version_templates`` (library settings) come right after "unidentified": a file whose title names a version type
    with a template of its own (nightcore, cover…) uses it (kind ``version``)."""
    templates = cfg.templates
    if facts.kind == "video":
        return "music_video", templates.music_video
    if facts.identified and version_templates:
        slug = organize.version_slug(facts.title)
        if slug and version_templates.get(slug):
            return "version", version_templates[slug]
    candidates = [
        ("unidentified", templates.unidentified, not facts.identified),
        ("soundtrack", templates.soundtrack, facts.soundtrack),
        ("various_artists", templates.various_artists, facts.various),
        ("compilation", templates.compilation, facts.compilation or facts.various),
        ("multi_disc", templates.multi_disc, facts.multi_disc),
        ("single", templates.single, facts.single),
        ("album", templates.album, not facts.single),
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
