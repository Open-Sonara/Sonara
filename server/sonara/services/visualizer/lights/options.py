"""What an administrator says about a light, and what a person chooses for their lights.

**A light** (``visualizer_lights.config``): ``zones`` (which lamps, segments or parts of it are lit together, and where they are: ``side``
and ``band``), ``max_brightness`` (nobody gets it brighter), ``pulse`` (off: it never follows single beats, whatever somebody
chooses), and what is special to its kind: ``mode`` (WLED: ``live`` or ``calm``), ``gamma`` (WLED, OpenRGB), ``certificate`` (a pinned
certificate, PEM), ``bridge_id`` (Hue).

**A person** (``lights`` in their Visualizer settings, ``preferences.VisualizerPreferences``): see :class:`LightChoices`.
"""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = ["MAX_ZONES", "Band", "LightChoices", "LightConfig", "LightZone", "Side"]

MAX_ZONES = 16
MAX_TARGETS = 64
Side = Literal["left", "center", "right"]
Band = Literal["bass", "mid", "treble", "all"]
Hex = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$"), AfterValidator(str.lower)]
_ZONE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_TARGET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class LightZone(_Part):
    """Lamps that are lit together. ``targets``: ids from the probe. ``side``: where they are, for "left and right". ``band``: what
    they follow with "bass, middle, treble"; ``all``: Sonara deals the bands out in the order of the zones."""

    id: str
    name: str = Field(min_length=1, max_length=60)
    targets: list[str] = Field(min_length=1, max_length=MAX_TARGETS)
    side: Side = "center"
    band: Band = "all"

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not _ZONE_ID.fullmatch(value):
            raise ValueError("small letters, digits, - and _ only")
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        text = " ".join(value.split())
        if not text or not text.isprintable():
            raise ValueError("needs a name on one line")
        return text

    @field_validator("targets")
    @classmethod
    def _targets(cls, value: list[str]) -> list[str]:
        if any(not _TARGET.fullmatch(t) for t in value):
            raise ValueError("isn't something the light offered")
        return list(dict.fromkeys(value))


class LightConfig(_Part):
    zones: list[LightZone] = Field(default_factory=list, max_length=MAX_ZONES)
    max_brightness: float = Field(default=0.8, ge=0.05, le=1.0)
    pulse: bool = True
    mode: Literal["live", "calm"] = "live"
    gamma: bool = True
    certificate: str = Field(default="", max_length=8000)
    bridge_id: str = Field(default="", pattern=r"^([0-9a-f]{16})?$")

    @model_validator(mode="after")
    def _once(self) -> LightConfig:
        ids = [z.id for z in self.zones]
        if len(set(ids)) != len(ids):
            raise ValueError("two zones have the same id")
        targets = [t for z in self.zones for t in z.targets]
        if len(set(targets)) != len(targets):
            raise ValueError("the same lamp is in two zones")
        return self

    def link_options(self) -> dict[str, Any]:
        """What an adapter needs to know (``adapters.base.Link.options``)."""
        return {
            "mode": self.mode,
            "gamma": self.gamma,
            "certificate": self.certificate,
            "bridge_id": self.bridge_id,
        }


class LightChoices(_Part):
    """How somebody's lights follow their music, within what the administrator allows for each.

    ``use``: which lights (empty: all that are open to this person). ``show``: ``whole`` (all the same), ``sides`` (left and right follow
    the balance), ``bands`` (bass, middle and treble in zones of their own) or ``gradient`` (the colors of the song along a strip and
    over the zones). ``react``: ``calm`` (colors only, no change with the sound), ``energy`` (brighter where the song is louder) or ``beat``
    (also a soft pulse with the beats). ``colors``: of the ``song`` (its cover, or what the visualizer shows) or ``own`` ones.
    ``brightness`` and ``intensity`` 0 to 1. ``rise_ms`` and ``fall_ms``: how fast it follows. ``quiet``: dark and slow, for the evening.
    ``gentle``: softer changes; null: when flashing is set to reduced. ``on_pause``: ``dim``, ``hold`` (stay as they are) or ``restore`` (as
    they were before, until the music goes on)."""

    use: list[uuid.UUID] = Field(default_factory=list, max_length=32)
    show: Literal["whole", "sides", "bands", "gradient"] = "gradient"
    react: Literal["calm", "energy", "beat"] = "energy"
    colors: Literal["song", "own"] = "song"
    own_colors: list[Hex] = Field(default_factory=list, max_length=6)
    brightness: float = Field(default=0.7, ge=0.05, le=1.0)
    intensity: float = Field(default=0.5, ge=0.0, le=1.0)
    rise_ms: int = Field(default=80, ge=0, le=5000)
    fall_ms: int = Field(default=600, ge=50, le=10000)
    quiet: bool = False
    gentle: bool | None = None
    on_pause: Literal["dim", "hold", "restore"] = "dim"

    @field_validator("use")
    @classmethod
    def _use(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return list(dict.fromkeys(value))
