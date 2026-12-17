"""Sonara Blend's settings: the server's ``blend`` group (cached for a few seconds, dropped when it's saved) and the
validated settings of one Blend, stored in the jsonb columns of ``blends``.

A Blend's settings are :class:`BlendConfig`: mode, weighting, ``rules``, ``voting``, ``refresh``, ``permissions``,
``sharing_request``, ``library`` and ``artwork``. :func:`defaults` gives what a type starts with, :func:`load` reads a
stored Blend (a value that no longer validates falls back to its type's default, so an old Blend never breaks a page),
:func:`apply` validates changes and :func:`problems` checks what only makes sense together or with this server's
limits. Messages are written for the person changing the settings.

Builders may add fields with a default to these models; old rows then read as the default.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any, Literal, get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Artist, Blend, Genre, RecordingVersionType
from sonara.services.blend import registry
from sonara.services.settings import BlendSettings, get_group

__all__ = [
    "ArtworkConfig",
    "BlendConfig",
    "Length",
    "Library",
    "Permissions",
    "Refresh",
    "Rules",
    "Sharing",
    "Voting",
    "apply",
    "check",
    "defaults",
    "dump",
    "enabled",
    "history_from",
    "invalidate",
    "load",
    "parse",
    "problems",
    "settings",
    "valid_zone",
]

# --- the server's settings ------------------------------------------------------------------------------------------

_lock = threading.Lock()
_cache: tuple[float, BlendSettings] | None = None
_TTL_S = 5.0


def settings(db: Session) -> BlendSettings:
    """The ``blend`` settings group (cached for 5 s)."""
    global _cache
    with _lock:
        entry = _cache
    if entry is not None and time.monotonic() - entry[0] < _TTL_S:
        return entry[1]
    fresh = get_group(db, "blend", BlendSettings)
    with _lock:
        _cache = (time.monotonic(), fresh)
    return fresh


def enabled(db: Session) -> bool:
    """Whether Blend is on for this server."""
    return settings(db).enabled


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


# --- one Blend's settings -------------------------------------------------------------------------------------------

Mode = Literal["maximum_compatibility", "balanced", "discovery", "comfort", "equal_representation", "experimental",
               "nostalgia", "custom"]  # fmt: skip
Weighting = Literal["equal", "compatibility_first", "listening_history", "round_robin", "host_priority",
                    "least_represented", "custom"]  # fmt: skip
assert get_args(Mode) == tuple(registry.MODES)
assert get_args(Weighting) == tuple(registry.WEIGHTINGS)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Length(_Strict):
    """How long the playlist is: a number of tracks, or minutes of music."""

    unit: Literal["tracks", "minutes"] = "tracks"
    value: int = Field(default=50, ge=10, le=1440)

    @model_validator(mode="after")
    def _bounds(self) -> Length:
        if self.unit == "tracks" and self.value > 500:
            raise ValueError("at most 500 tracks")
        if self.unit == "minutes" and self.value < 30:
            raise ValueError("at least 30 minutes")
        return self


class Pools(_Strict):
    """Where a custom Blend's tracks come from: how much each source counts (0: not used)."""

    shared_favorites: int = Field(default=3, ge=0, le=10)
    own_favorites: int = Field(default=3, ge=0, le=10)
    recent: int = Field(default=2, ge=0, le=10)
    forgotten: int = Field(default=1, ge=0, le=10)
    similar_artists: int = Field(default=2, ge=0, le=10)
    related_recordings: int = Field(default=1, ge=0, le=10)
    discoveries: int = Field(default=2, ge=0, le=10)
    bridges: int = Field(default=1, ge=0, le=10)
    exploration: int = Field(default=0, ge=0, le=10)

    def weights(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in registry.POOLS}


class Versions(_Strict):
    """``one_per_work``: only one version of a song. ``choice``: the version the group as a whole prefers, or two when
    groups of participants clearly prefer different ones. ``exclude``: version types that stay out (slugs)."""

    one_per_work: bool = True
    choice: Literal["collective", "both"] = "collective"
    exclude: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("exclude")
    @classmethod
    def _slugs(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(v.strip().lower()[:32] for v in value if v.strip()))


class GenreRule(_Strict):
    """Genre ids. An included or excluded genre counts with its subgenres."""

    include: list[uuid.UUID] = Field(default_factory=list, max_length=50)
    exclude: list[uuid.UUID] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _apart(self) -> GenreRule:
        self.include, self.exclude = list(dict.fromkeys(self.include)), list(dict.fromkeys(self.exclude))
        if set(self.include) & set(self.exclude):
            raise ValueError("a genre can't be both wanted and left out")
        return self


class LanguageRule(_Strict):
    """Language codes as Sonara stores them (``en``, ``ja``, ``zxx`` for instrumental)."""

    include: list[str] = Field(default_factory=list, max_length=50)
    exclude: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("include", "exclude")
    @classmethod
    def _codes(cls, value: list[str]) -> list[str]:
        from sonara.services.metadata import categories

        out: list[str] = []
        for raw in value:
            code = categories.normalize_language(raw)
            if code is None:
                raise ValueError(f"{raw!r} isn't a language code such as en, ja or zxx")
            if code not in out:
                out.append(code)
        return out

    @model_validator(mode="after")
    def _apart(self) -> LanguageRule:
        if set(self.include) & set(self.exclude):
            raise ValueError("a language can't be both wanted and left out")
        return self


class Content(_Strict):
    """What may be in the playlist at all. It also counts for tracks people add or suggest."""

    explicit: Literal["any", "clean_only"] = "any"
    genres: GenreRule = Field(default_factory=GenreRule)
    languages: LanguageRule = Field(default_factory=LanguageRule)
    decades: list[int] = Field(default_factory=list, max_length=20)  # 1980: 1980 to 1989; empty: any
    artists_exclude: list[uuid.UUID] = Field(default_factory=list, max_length=200)

    @field_validator("decades")
    @classmethod
    def _decades(cls, value: list[int]) -> list[int]:
        if any(v % 10 or not 1850 <= v <= 2100 for v in value):
            raise ValueError("decades are years like 1980")
        return sorted(set(value))


class Turnover(_Strict):
    """How much of the playlist changes with a refresh, in percent (pinned tracks always stay)."""

    min: int = Field(default=0, ge=0, le=100)
    max: int = Field(default=100, ge=0, le=100)

    @model_validator(mode="after")
    def _order(self) -> Turnover:
        if self.min > self.max:
            raise ValueError("the smallest share of new tracks can't be above the largest")
        return self


class Sound(_Strict):
    """Limits on how tracks sound (analyzed tracks only); None: no limit. Energy and danceability are percent."""

    energy_min: int | None = Field(default=None, ge=0, le=100)
    danceability_min: int | None = Field(default=None, ge=0, le=100)
    bpm_min: int | None = Field(default=None, ge=40, le=250)
    bpm_max: int | None = Field(default=None, ge=40, le=250)

    @model_validator(mode="after")
    def _order(self) -> Sound:
        if self.bpm_min is not None and self.bpm_max is not None and self.bpm_min > self.bpm_max:
            raise ValueError("the lowest tempo can't be above the highest")
        return self


class Nostalgia(_Strict):
    """The years to look back at (of listening, and of releases); None: all earlier ones."""

    from_year: int | None = Field(default=None, ge=1900, le=2100)
    to_year: int | None = Field(default=None, ge=1900, le=2100)

    @model_validator(mode="after")
    def _order(self) -> Nostalgia:
        if self.from_year is not None and self.to_year is not None and self.from_year > self.to_year:
            raise ValueError("the first year can't be after the last")
        return self


class ExtensionChoice(_Strict):
    """A module's extension the Blend uses (decisions §12.3), with the settings its form asked for."""

    module_id: str = Field(min_length=1, max_length=64)
    key: str = Field(min_length=1, max_length=64)
    config: dict[str, Any] = Field(default_factory=dict)

    @field_validator("config")
    @classmethod
    def _small(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(repr(value)) > 8_000:
            raise ValueError("the extension's settings are too large")
        return value


class Rules(_Strict):
    """What the playlist is made of. ``familiarity``: 100 only music someone knows, 0 only music nobody knows;
    ``no_repeat_days``: a track that left doesn't come back sooner; ``max_track_age_days``: only tracks added to the
    library in that time."""

    length: Length = Field(default_factory=Length)
    familiarity: int = Field(default=70, ge=0, le=100)
    allow_unfamiliar: bool = True
    pools: Pools = Field(default_factory=Pools)  # used by the mode ``custom``
    artist_max: int = Field(default=3, ge=1, le=100)
    album_max: int = Field(default=2, ge=1, le=100)
    versions: Versions = Field(default_factory=Versions)
    content: Content = Field(default_factory=Content)
    max_track_age_days: int | None = Field(default=None, ge=1, le=36500)
    no_repeat_days: int = Field(default=14, ge=0, le=365)
    turnover: Turnover = Field(default_factory=Turnover)
    availability: Literal["everyone", "listener", "anyone", "external", "any"] = "everyone"
    order: Literal["smooth", "shuffle", "alternate", "best_first"] = "smooth"
    sound: Sound = Field(default_factory=Sound)
    bridges: bool = True
    nostalgia: Nostalgia | None = None
    external_discoveries: bool = False
    extensions: list[ExtensionChoice] = Field(default_factory=list, max_length=10)


class Threshold(_Strict):
    """How many dislikes and vetoes remove a track: a number of votes, or a percentage of the people who may vote."""

    unit: Literal["votes", "percent"] = "votes"
    value: int = Field(default=2, ge=1, le=100)


class Voting(_Strict):
    enabled: bool = True
    rule: Literal["none", "any", "majority", "unanimous", "host", "threshold"] = "none"
    threshold: Threshold = Field(default_factory=Threshold)  # used by the rule ``threshold``
    applies_to: Literal["suggestions", "discoveries", "everything"] = "suggestions"
    open_days: int = Field(default=7, ge=1, le=90)
    anonymous_vetoes: bool = True


class Refresh(_Strict):
    """When the playlist is made again by itself. ``weekday``: Monday is 0; ``day``: of the month (29 to 31 mean the last
    day of shorter months); ``hour``: in the Blend's time zone."""

    cadence: Literal["manual", "daily", "weekly", "monthly"] = "weekly"
    weekday: int = Field(default=0, ge=0, le=6)
    day: int = Field(default=1, ge=1, le=31)
    hour: int = Field(default=6, ge=0, le=23)
    on_join: bool = True
    on_leave: bool = True
    on_taste_change: bool = True
    on_new_music: bool = False


class ParticipantPermissions(_Strict):
    vote: bool = True
    suggest: bool = True
    curate: bool = False
    approve: bool = False
    generate: bool = False
    invite: bool = False


class CuratorPermissions(_Strict):
    generate: bool = True
    invite: bool = False


class AdministratorPermissions(_Strict):
    guest_links: bool = True
    configure: bool = True


class GuestPermissions(_Strict):
    vote: bool = True


class Permissions(_Strict):
    """The parts of the role matrix the owner may change (``access.py`` has the whole matrix)."""

    administrator: AdministratorPermissions = Field(default_factory=AdministratorPermissions)
    curator: CuratorPermissions = Field(default_factory=CuratorPermissions)
    participant: ParticipantPermissions = Field(default_factory=ParticipantPermissions)
    guest: GuestPermissions = Field(default_factory=GuestPermissions)


class Sharing(_Strict):
    """A person's switches (``blend_members.sharing``), and what a host proposes (``blends.sharing_request``). What each
    one turns off: ``registry.SWITCHES`` and decisions §8.3; ``taste.for_blend`` applies them. Only true and false are
    accepted: nothing is agreed to by a conversion."""

    model_config = ConfigDict(extra="forbid", strict=True)

    artists: bool = True
    tracks: bool = True
    genres: bool = True
    history: bool = True
    statistics: bool = True
    attribution: bool = True
    historical: bool = True
    compatibility: bool = True
    explicit_preference: bool = True
    private_sessions: bool = False
    modules: bool = False

    @classmethod
    def read(cls, raw: Mapping[str, Any] | None) -> Sharing:
        """Stored switches, strictly: anything that isn't a stored ``true`` counts as off. A person who agreed to
        nothing (or whose row is damaged) shares nothing."""
        raw = raw if isinstance(raw, Mapping) else {}
        return cls(**{name: raw.get(name) is True for name in cls.model_fields})

    def on(self, *names: str) -> bool:
        return all(getattr(self, name) for name in names)

    @property
    def contributes(self) -> bool:
        """Whether anything about the person's taste may be used at all."""
        return self.artists or self.tracks or self.genres

    def raised(self, before: Sharing) -> list[str]:
        """The switches that are on now and weren't before."""
        return [n for n in type(self).model_fields if getattr(self, n) and not getattr(before, n)]


assert tuple(Sharing.model_fields) == tuple(registry.SWITCHES)
assert Sharing().model_dump() == registry.SWITCH_DEFAULTS


class Library(_Strict):
    """Which linked collections the Blend fills by itself once someone made them (nothing is created by itself)."""

    fill_shared_favorites: bool = True
    fill_discoveries: bool = True
    fill_archive: bool = True


class ArtworkConfig(_Strict):
    """The cover. ``auto``: the website's mosaic, no image on the server. ``inputs_hash`` is what the last drawn cover
    was made from; the ``artwork`` job writes it, requests can't."""

    mode: Literal["auto", "generated", "template", "uploaded"] = "auto"
    layout: Literal["mosaic", "initials", "artists", "gradient"] = "mosaic"
    show_title: bool = True
    template_id: uuid.UUID | None = None
    inputs_hash: str | None = Field(default=None, max_length=64)


class BlendConfig(_Strict):
    """All settings of a Blend that validate together (columns of ``blends``)."""

    mode: Mode = "balanced"
    weighting: Weighting = "equal"
    rules: Rules = Field(default_factory=Rules)
    voting: Voting = Field(default_factory=Voting)
    refresh: Refresh = Field(default_factory=Refresh)
    permissions: Permissions = Field(default_factory=Permissions)
    sharing_request: Sharing = Field(default_factory=Sharing)
    library: Library = Field(default_factory=Library)
    artwork: ArtworkConfig = Field(default_factory=ArtworkConfig)


SECTIONS: dict[str, type[_Strict]] = {
    "rules": Rules,
    "voting": Voting,
    "refresh": Refresh,
    "permissions": Permissions,
    "sharing_request": Sharing,
    "library": Library,
    "artwork": ArtworkConfig,
}

# What each type starts with, as changes to the defaults above (decisions §3).
TYPE_DEFAULTS: dict[str, dict[str, Any]] = {
    "duo": {},
    "group": {},
    "family": {"mode": "maximum_compatibility", "rules": {"content": {"explicit": "clean_only"}},
               "voting": {"rule": "any", "applies_to": "everything"}},
    "party": {"mode": "maximum_compatibility", "refresh": {"cadence": "manual", "on_taste_change": False},
              "rules": {"length": {"value": 80}, "artist_max": 2, "album_max": 1,
                        "sound": {"energy_min": 55, "danceability_min": 50}, "order": "smooth"}},
    "discovery": {"mode": "discovery", "rules": {"familiarity": 20, "no_repeat_days": 60, "turnover": {"min": 50},
                                                 "external_discoveries": True}},
    "throwback": {"mode": "nostalgia", "refresh": {"cadence": "monthly"},
                  "rules": {"familiarity": 100, "allow_unfamiliar": False, "nostalgia": {}}},
    "genre": {},
    "temporary": {"refresh": {"cadence": "daily"}},
    "custom": {"mode": "custom"},
}  # fmt: skip
assert tuple(TYPE_DEFAULTS) == tuple(registry.TYPES)


def _merge(base: dict[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in changes.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def defaults(type_: str, limits: BlendSettings | None = None) -> BlendConfig:
    """What a Blend of this type starts with (with ``limits``: never longer than this server allows)."""
    config = BlendConfig.model_validate(_merge(BlendConfig().model_dump(mode="json"), TYPE_DEFAULTS[type_]))
    if limits is not None and config.rules.length.value > limits.max_tracks:
        config.rules.length = Length(value=limits.max_tracks)
    return config


def dump(config: BaseModel) -> dict[str, Any]:
    """A section as it's stored."""
    return config.model_dump(mode="json")


def _tolerant[T: _Strict](model: type[T], raw: Any, fallback: T) -> T:
    """Stored values, key by key: what no longer validates is the fallback's."""
    if not isinstance(raw, Mapping):
        return fallback
    known = {k: v for k, v in raw.items() if k in model.model_fields}
    base = fallback.model_dump(mode="json")
    try:
        return model.model_validate({**base, **known})
    except ValidationError:
        kept = dict(base)
        for name, value in known.items():
            try:
                model.model_validate({**kept, name: value})
            except ValidationError:
                continue
            kept[name] = value
        return model.model_validate(kept)


def load(blend: Blend) -> BlendConfig:
    """A stored Blend's settings. Never raises. ``sharing_request`` reads strictly: a switch that isn't stored isn't
    asked for."""
    base = defaults(blend.type if blend.type in TYPE_DEFAULTS else "custom")
    parts: dict[str, Any] = {
        name: _tolerant(model, getattr(blend, name), getattr(base, name))
        for name, model in SECTIONS.items()
        if name != "sharing_request"
    }
    parts["sharing_request"] = Sharing.read(blend.sharing_request)
    mode = blend.mode if blend.mode in registry.MODES else base.mode
    weighting = blend.weighting if blend.weighting in registry.WEIGHTINGS else base.weighting
    return base.model_copy(update={**parts, "mode": mode, "weighting": weighting})


def _fields(exc: ValidationError, prefix: str = "") -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for err in exc.errors():
        name = ".".join([*([prefix] if prefix else []), *(str(p) for p in err["loc"])]) or "settings"
        out.setdefault(name, []).append(str(err["msg"]).removeprefix("Value error, "))
    return out


def parse[T: _Strict](model: type[T], raw: Mapping[str, Any], *, prefix: str = "") -> T:
    """``raw`` as ``model``; ValidationFailed with messages per field (``rules.length.value``)."""
    try:
        return model.model_validate(dict(raw))
    except ValidationError as exc:
        raise ValidationFailed(_fields(exc, prefix)) from exc


def apply(config: BlendConfig, changes: Mapping[str, Any]) -> BlendConfig:
    """``config`` with ``changes``: objects are merged into what's there (``{"rules": {"artist_max": 2}}`` changes only
    that), lists and values replace. Raises ValidationFailed. ``artwork.inputs_hash`` can't be set this way."""
    base = config.model_dump(mode="json")
    merged = _merge(base, changes)
    if isinstance(merged.get("artwork"), dict):
        merged["artwork"]["inputs_hash"] = config.artwork.inputs_hash
    for name in ("nostalgia",):  # an optional object: given, it replaces
        given = changes.get("rules")
        if isinstance(given, Mapping) and name in given:
            merged["rules"][name] = given[name]
    return parse(BlendConfig, merged)


def valid_zone(name: str) -> bool:
    """Whether ``name`` is an IANA time zone this server knows."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return bool(name)


def problems(
    config: BlendConfig,
    *,
    type_: str,
    limits: BlendSettings,
    expires_at: datetime | None = None,
    now: datetime | None = None,
) -> dict[str, list[str]]:
    """What doesn't work together or is beyond this server's limits: ``{field: [what to do]}`` (empty: fine)."""
    out: dict[str, list[str]] = {}
    rules = config.rules

    def say(name: str, message: str) -> None:
        out.setdefault(name, []).append(message)

    if rules.length.unit == "tracks" and rules.length.value > limits.max_tracks:
        say("rules.length.value", f"This server allows at most {limits.max_tracks} tracks in a Blend.")
    if type_ == "genre" and not rules.content.genres.include:
        say("rules.content.genres.include", "Choose at least one genre for a Genre Blend.")
    if type_ == "temporary" and expires_at is None:
        say("expires_at", "Choose when this Blend ends.")
    if expires_at is not None and expires_at <= (now or utcnow()):
        say("expires_at", "Choose an end in the future.")
    if config.mode == "custom" and not any(rules.pools.weights().values()):
        say("rules.pools", "Choose at least one source for the tracks.")
    if config.mode == "discovery" and not rules.allow_unfamiliar:
        say(
            "rules.allow_unfamiliar",
            "The discovery mode needs unfamiliar music. Allow it or choose another mode.",
        )
    votes = config.voting.threshold
    if config.voting.rule == "threshold" and votes.unit == "votes" and votes.value > limits.max_participants:
        say("voting.threshold.value",
                f"A Blend has at most {limits.max_participants} participants, so that many votes can't come in.")  # fmt: skip
    return out


def check(
    db: Session,
    config: BlendConfig,
    *,
    type_: str,
    expires_at: datetime | None = None,
    now: datetime | None = None,
    only: set[str] | None = None,
    before: BlendConfig | None = None,
) -> None:
    """Raise ValidationFailed for what :func:`problems` finds and for genres, artists, version types and extensions this
    server doesn't have. ``only``: just these parts (``{"rules", "voting"}``), so a genre that was deleted long ago doesn't
    keep anyone from changing something else. ``before``: the settings until now (extensions that were chosen already and
    don't change aren't checked again)."""
    found = problems(config, type_=type_, limits=settings(db), expires_at=expires_at, now=now)
    content = config.rules.content
    genres = {*content.genres.include, *content.genres.exclude}
    if genres:
        known = set(db.scalars(select(Genre.id).where(Genre.id.in_(genres))))
        for name in ("include", "exclude"):
            if set(getattr(content.genres, name)) - known:
                found.setdefault(f"rules.content.genres.{name}", []).append(
                    "A chosen genre doesn't exist anymore."
                )
    if content.artists_exclude:
        artists = set(db.scalars(select(Artist.id).where(Artist.id.in_(content.artists_exclude))))
        if set(content.artists_exclude) - artists:
            found.setdefault("rules.content.artists_exclude", []).append(
                "A chosen artist isn't in the library."
            )
    if config.rules.versions.exclude:
        slugs = set(db.scalars(select(RecordingVersionType.slug)))
        unknown = [s for s in config.rules.versions.exclude if s not in slugs]
        if unknown:
            found.setdefault("rules.versions.exclude", []).append(
                f"Unknown version type: {', '.join(unknown)}."
            )
    if config.rules.extensions:
        from sonara.services.blend import extensions

        found.update(
            extensions.problems(db, config.rules.extensions, before.rules.extensions if before else ())
        )
    if only is not None:
        found = {name: messages for name, messages in found.items() if name.split(".", 1)[0] in only}
    if found:
        raise ValidationFailed(found)


def history_from(value: date | None, *, today: date | None = None) -> date | None:
    """A ``history_from`` day as it may be stored: not in the future (then today)."""
    if value is None:
        return None
    return min(value, today or utcnow().date())
