"""A person's Visualizer settings (``user_preferences.preferences["visualizer"]``, a server-managed key: only
``PATCH /visualizer/settings`` writes it, ``PUT /me/preferences`` keeps it). They hold on every device; what depends on the
machine is in ``devices``.

``enabled`` (off: nothing of it is shown to this person), ``start_preset`` (what opens when nothing else decides; empty: the
one used last, else the server's first), ``palette``, ``keep_choice`` (how long a preset chosen by hand wins over rules and
rotation: until the next song a rule fits, for this session, always), ``rules_enabled``, ``rotation_collection`` (presets
take turns from this collection), ``track_info`` (title and artist: always, for a moment when the song changes, never),
``lyrics``, ``disabled_categories``, ``safety``, ``privacy``, ``artwork_motion`` (covers may move) and ``lights`` (how their
lamps follow the music, ``lights/options.py``).

``safety`` holds for every picture, also recordings and displays: ``standard`` flashing keeps below three flashes a
second, ``reduced`` also softens beats, ``full`` is only followed on a device where strong effects were accepted
(``devices.DeviceSettings.strong_allowed``). The system's own setting for reduced motion always counts too.

``privacy``: whether other screens (``displays``) and pages for streaming software (``overlays``) may follow this person's
players, whether programs with a key get the raw waveform (``waveform_to_apps``, off) and whether the presets they use are
counted for them (``usage``, off; switching it off again deletes the numbers).

Stored values are validated again when they're read; what no longer validates falls back to its default.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import update as update_rows
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import User, UserPreferences
from sonara.services.visualizer import config, refs, registry
from sonara.services.visualizer.lights.options import LightChoices

KEY = "visualizer"

__all__ = ["KEY", "Lyrics", "Palette", "Privacy", "Safety", "VisualizerPreferences", "available", "changed_fields", "get",
           "problems", "update"]  # fmt: skip

Flashing = Literal["reduced", "standard", "full"]
Motion = Literal["reduced", "standard"]
Hex = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$"), AfterValidator(str.lower)]


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Palette(_Part):
    """Where colors come from. ``locked``: neither a preset nor a rule changes them. ``colors``: with ``custom``.
    ``look``: all colors as shades of one, or with the strongest contrast, whatever the source (for people who need it)."""

    source: Literal["preset", "artwork", "playlist", "theme", "custom", "genre", "time", "procedural"] = (
        "preset"
    )
    colors: list[Hex] = Field(default_factory=list, max_length=6)
    behavior: Literal["fixed", "rotate", "beat"] = "fixed"
    locked: bool = False
    look: Literal["normal", "monochrome", "high_contrast"] = "normal"


class Lyrics(_Part):
    """Lyrics over the picture. ``style``: the line that is sung, that line with its words as they come, or several lines
    moving up."""

    on: bool = False
    style: Literal["line", "words", "scroll"] = "line"
    size: float = Field(default=1.0, ge=0.5, le=2.5)
    position: Literal["top", "middle", "bottom"] = "bottom"
    background: bool = True  # something dark behind them, so they can be read on any picture


class Safety(_Part):
    flashing: Flashing = "standard"
    motion: Motion = "standard"
    brightness: float = Field(default=1.0, ge=0.1, le=1.0)
    contrast: float = Field(default=1.0, ge=0.5, le=1.5)
    intensity: float = Field(default=1.0, ge=0.0, le=1.0)
    speed: float = Field(default=1.0, ge=0.1, le=2.0)


class Privacy(_Part):
    displays: bool = True
    overlays: bool = True
    waveform_to_apps: bool = False
    usage: bool = False


class VisualizerPreferences(_Part):
    enabled: bool = True
    start_preset: refs.PresetRef | None = None
    palette: Palette = Field(default_factory=Palette)
    keep_choice: Literal["song", "session", "always"] = "song"
    rules_enabled: bool = True
    rotation_collection: uuid.UUID | None = None
    track_info: Literal["always", "change", "off"] = "change"
    lyrics: Lyrics = Field(default_factory=Lyrics)
    disabled_categories: list[Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]] = Field(
        default_factory=list, max_length=40
    )
    safety: Safety = Field(default_factory=Safety)
    privacy: Privacy = Field(default_factory=Privacy)
    artwork_motion: bool = True
    lights: LightChoices = Field(default_factory=LightChoices)

    @field_validator("disabled_categories")
    @classmethod
    def _once(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


assert get_args(Flashing)[0] == "reduced"  # in this order: from the calmest


def problems(exc: ValidationError) -> ValidationFailed:
    """What didn't validate, for the client: a path and a sentence each, never the value."""
    fields: dict[str, list[str]] = {}
    for err in exc.errors(include_input=False, include_url=False):
        name = ".".join(str(p) for p in err["loc"]) or "settings"
        text = (
            "isn't a setting"
            if err["type"] == "extra_forbidden"
            else str(err["msg"]).removeprefix("Value error, ")
        )
        fields.setdefault(name[:200], []).append(text)
    return ValidationFailed(fields)


def tolerant[M: BaseModel](model: type[M], raw: Any) -> M:
    """``raw`` as the model, with the default for whatever no longer validates (also inside its sections)."""
    if not isinstance(raw, dict):
        return model()
    known = {k: v for k, v in raw.items() if k in model.model_fields}
    try:
        return model.model_validate(known)
    except ValidationError:
        kept: dict[str, Any] = {}
        for name, value in known.items():
            section = model.model_fields[name].annotation
            if isinstance(section, type) and issubclass(section, BaseModel):
                kept[name] = tolerant(section, value).model_dump(mode="json")
                continue
            try:
                model.model_validate({name: value})
            except ValidationError:
                continue
            kept[name] = value
        return model.model_validate(kept)


def merged[M: BaseModel](model: type[M], current: M, changes: dict[str, Any]) -> M:
    """``current`` with the changes: a section (an object) changes only the keys it names, null puts a setting or a whole
    section back to its default. ValidationFailed with a path per problem."""
    unknown = [k for k in changes if k not in model.model_fields]
    if unknown:
        raise ValidationFailed({str(k)[:60]: ["isn't a setting"] for k in unknown[:10]})
    value = current.model_dump(mode="json")
    for name, change in changes.items():
        if change is None:
            value.pop(name, None)
        elif isinstance(change, dict) and isinstance(value.get(name), dict):
            section = {k: v for k, v in {**value[name], **change}.items() if v is not None}
            value[name] = section
        else:
            value[name] = change
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        raise problems(exc) from exc


def _stored(db: Session, user: User | uuid.UUID) -> Any:
    row = db.get(UserPreferences, user.id if isinstance(user, User) else user)
    return (row.preferences or {}).get(KEY) if row is not None else None


def get(db: Session, user: User | uuid.UUID) -> VisualizerPreferences:
    """A person's settings (defaults when nothing is stored)."""
    return tolerant(VisualizerPreferences, _stored(db, user))


def available(db: Session, user: User) -> bool:
    """Whether the Visualizer is there for this person: on for the server, on for them, and they may play music."""
    return user.has_permission(registry.READ) and config.enabled(db) and get(db, user).enabled


def changed_fields(before: VisualizerPreferences, after: VisualizerPreferences) -> list[str]:
    """The names of the settings that differ (for events: names, never values)."""
    old, new = before.model_dump(), after.model_dump()
    return [name for name in new if old[name] != new[name]]


def _rotation_column(db: Session, user: User, chosen: uuid.UUID | None) -> None:
    """``visualizer_collections.is_rotation_default`` says the same as the setting, for the person's own collections."""
    from sonara.models import VisualizerCollection as Row

    db.execute(update_rows(Row).where(Row.user_id == user.id, Row.is_rotation_default, Row.id != chosen)
               .values(is_rotation_default=False, updated_at=Row.updated_at))  # fmt: skip
    if chosen is not None:
        db.execute(update_rows(Row).where(Row.user_id == user.id, Row.id == chosen)
                   .values(is_rotation_default=True, updated_at=Row.updated_at))  # fmt: skip


def update(db: Session, user: User, changes: dict[str, Any]) -> VisualizerPreferences:
    """Change some settings and store them (:func:`merged`). ``start_preset`` and ``rotation_collection`` have to be
    something this person can use, and ``disabled_categories`` categories the engine has. Switching ``privacy.usage`` off
    deletes what was counted. Tells their other devices."""
    from sonara.services.visualizer import catalog, events, live, presets

    before = get(db, user)
    result = merged(VisualizerPreferences, before, changes)
    if result.start_preset is not None and result.start_preset != before.start_preset:
        presets.readable(db, user, result.start_preset, field="start_preset")
    if result.rotation_collection is not None and result.rotation_collection != before.rotation_collection:
        presets.check_collection(db, user, result.rotation_collection, field="rotation_collection")
    if "disabled_categories" in changes:
        unknown = [c for c in result.disabled_categories if c not in catalog.catalog().categories]
        if unknown:
            raise ValidationFailed({"disabled_categories": [f"there is no category {unknown[0]!r}"]})
    row = db.get(UserPreferences, user.id)
    if row is None:
        row = UserPreferences(user_id=user.id)
        db.add(row)
        db.flush()
    row.preferences = {**(row.preferences or {}), KEY: result.model_dump(mode="json")}
    db.flush()
    if result.rotation_collection != before.rotation_collection:
        _rotation_column(db, user, result.rotation_collection)
    if before.privacy.usage and not result.privacy.usage:
        from sonara.services.visualizer import usage

        usage.forget(db, user)
    names = changed_fields(before, result)
    if {"enabled", "privacy"} & set(names):
        live.recheck(db, user.id)  # who follows their players
    if names:
        events.publish(db, user.id, "visualizer.settings.updated", {"what": "person", "fields": names})
    return result
