"""Shapes of the Visualizer's lights (Phase 44). What the settings mean: ``services/visualizer/lights/options.py``."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from pydantic import AfterValidator, ConfigDict, Field

from sonara.schemas.common import Schema, UTCDateTime, Written
from sonara.services.visualizer.lights.options import MAX_ZONES, LightChoices, LightZone

Kind = Literal["wled", "home_assistant", "hue", "openrgb"]
Status = Literal["unchecked", "ok", "unreachable", "refused", "failing", "paused"]
Allowed = Literal["admins", "everyone", "chosen"]


def _one_line(value: str) -> str:
    text = " ".join(value.split())
    if not text or not text.isprintable():
        raise ValueError("needs a name on one line")
    return text


Name = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(_one_line)]


# --- for everybody who may use them ---------------------------------------------------------------------------------------


class LightZoneOut(Schema):
    id: str
    name: str
    side: str
    band: str


class LightOut(Schema):
    """A light this person may use. ``in_use``: somebody else's music has it now. ``follows_beats``: fast enough for pulses, and allowed to."""

    id: uuid.UUID
    name: str
    kind: Kind
    zones: list[LightZoneOut]
    max_brightness: float
    follows_beats: bool
    status: Status
    message: str | None
    in_use: bool


class LightSessionLight(Schema):
    """``status``: ``starting``, ``on``, ``retrying`` (it failed, Sonara tries again), ``paused`` (it failed too often, or refuses), ``resting``
    (as before while the music is paused), ``in_use`` (somebody else's music has it). ``code`` and ``message``: what went wrong."""

    id: uuid.UUID
    status: Literal["starting", "on", "retrying", "paused", "resting", "in_use"]
    code: str | None
    message: str | None


class LightSession(Schema):
    """Lights that are on. ``device_id``: the player they follow now (``follows`` ``any``: whichever plays). ``basis``: where the sound comes
    from: ``live`` (the player itself), ``stored`` (the analysis on the server) or ``calm`` (nobody knows it: only calm colors)."""

    id: uuid.UUID
    started_at: UTCDateTime
    origin: Literal["person", "flow"]
    device_id: uuid.UUID | None
    follows: Literal["device", "any"]
    state: Literal["playing", "paused", "resting", "waiting"]
    basis: Literal["live", "stored", "calm"] | None
    lights: list[LightSessionLight]


class LightSessionEnded(Schema):
    """``reason``: ``stopped``, ``player_gone`` (no word from the player for a minute), ``idle`` (nothing played for a quarter of an hour),
    ``lights_off``, ``none`` (no light is open to this person any more), ``recovery``, ``server`` (it was stopped), ``person``, ``account``,
    ``in_use``, ``restarted`` or ``failed``. ``put_back`` false: a device couldn't be put back yet; Sonara tries again."""

    reason: str
    at: UTCDateTime
    put_back: bool


class LightSessionOut(Schema):
    session: LightSession | None
    ended: LightSessionEnded | None


class LightsOut(LightSessionOut):
    """``enabled`` false: no lights here now (``reason`` ``lights_off`` or ``recovery``). ``gentle``: softer changes, as the settings and the
    person's flashing setting say together."""

    enabled: bool
    reason: Literal["lights_off", "recovery"] | None
    lights: list[LightOut]
    settings: LightChoices
    gentle: bool


class LightSettingsOut(Schema):
    settings: LightChoices


class LightSessionStart(Written):
    """``device_id`` null: whatever plays. ``lights`` null: those chosen in the settings."""

    model_config = ConfigDict(extra="forbid")

    device_id: uuid.UUID | None = None
    lights: list[uuid.UUID] | None = Field(default=None, min_length=1, max_length=32)


class LightSessionStopped(Schema):
    """How many devices were on. ``put_back`` false: one couldn't be put back yet; Sonara tries again."""

    lights: int
    put_back: bool


# --- for administrators ---------------------------------------------------------------------------------------------------


class LightCertificate(Schema):
    fingerprint: str
    expires_at: UTCDateTime


class LightCertificateShown(LightCertificate):
    """One nobody accepted yet. ``pem``: send it back as ``certificate`` once somebody compared the fingerprint."""

    pem: str


class LightDevice(Schema):
    """A device, without its key. ``certificate``: the one that was accepted. ``to_be_put_back``: its lamps still show Sonara's colors, or
    are in use."""

    id: uuid.UUID
    name: str
    kind: Kind
    address: str
    has_credentials: bool
    bridge_id: str | None
    certificate: LightCertificate | None
    zones: list[LightZone]
    max_brightness: float
    pulse: bool
    mode: Literal["live", "calm"]
    gamma: bool
    allowed: Allowed
    allowed_users: list[uuid.UUID]
    enabled: bool
    status: Status
    last_error: str | None
    message: str | None
    failures: int
    checked_at: UTCDateTime | None
    in_use: bool
    to_be_put_back: bool
    created_at: UTCDateTime
    updated_at: UTCDateTime


class _Looked(Written):
    model_config = ConfigDict(extra="forbid")

    credentials: str | None = Field(default=None, max_length=4096)
    pairing: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    certificate: str | None = Field(default=None, max_length=12_000)
    mode: Literal["live", "calm"] | None = None
    gamma: bool | None = None


class LightLook(_Looked):
    """``credentials``: Home Assistant's long-lived access token. ``pairing``: from pairing a Hue bridge. ``certificate``: one that was
    accepted (PEM)."""

    kind: Kind
    address: str = Field(min_length=1, max_length=300)


class LightDeviceCreate(LightLook):
    name: Name
    zones: list[LightZone] = Field(default_factory=list, max_length=MAX_ZONES)
    max_brightness: float | None = Field(default=None, ge=0.05, le=1.0, allow_inf_nan=False)
    pulse: bool | None = None
    allowed: Allowed = "admins"
    allowed_users: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    enabled: bool = True


class LightDeviceUpdate(_Looked):
    """Only what is named changes. ``certificate`` empty: check it like everywhere again."""

    name: Name | None = None
    address: str | None = Field(default=None, min_length=1, max_length=300)
    zones: list[LightZone] | None = Field(default=None, max_length=MAX_ZONES)
    max_brightness: float | None = Field(default=None, ge=0.05, le=1.0, allow_inf_nan=False)
    pulse: bool | None = None
    allowed: Allowed | None = None
    allowed_users: list[uuid.UUID] | None = Field(default=None, max_length=500)
    enabled: bool | None = None


class LightTarget(Schema):
    """Something that can be lit on its own. ``kind``: segment, light, room, group, part."""

    id: str
    name: str
    kind: str
    color: bool
    leds: int


class LightNote(Schema):
    """Something to know before it's saved."""

    code: str
    message: str


class LightFound(Schema):
    """``identity``: what tells it from others of its kind (a MAC address, a bridge id)."""

    name: str
    model: str
    identity: str | None
    updates_per_s: float
    targets: list[LightTarget]
    notes: list[LightNote]
    suggested_zones: list[LightZone]


class LightProblem(Schema):
    code: str
    message: str


class LightLooked(Schema):
    """``ok`` with ``found``, or ``error``; ``certificate``: one to compare and accept, when that is what is missing."""

    ok: bool
    found: LightFound | None
    error: LightProblem | None
    certificate: LightCertificateShown | None


class LightChecked(LightLooked):
    light: LightDevice


class LightTested(Schema):
    ok: bool
    error: LightProblem | None
    light: LightDevice


class LightPairing(Written):
    """``certificate``: the one a bridge not signed by Signify showed, sent back once somebody compared it."""

    model_config = ConfigDict(extra="forbid")

    address: str = Field(min_length=1, max_length=300)
    certificate: str | None = Field(default=None, max_length=16_384)


class LightPaired(Schema):
    """``press_button``: call again within 30 seconds after its button was pressed. ``paired``: save the light with ``pairing``. ``verified``
    false: a very old bridge with a certificate of its own; compare ``bridge_id`` with the one on its bottom."""

    state: Literal["press_button", "paired", "failed"]
    bridge_id: str | None
    verified: bool | None
    pairing: str | None
    error: LightProblem | None
    certificate: LightCertificateShown | None = None


class LightDevices(Schema):
    items: list[LightDevice]
