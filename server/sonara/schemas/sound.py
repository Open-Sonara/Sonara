"""The equalizer's shapes (Phase 32): bands, a chain of them with a preamp, saved presets and songs' own EQs.

The web player builds each band as a Web Audio ``BiquadFilterNode``, so the band types are the ones browsers
offer. Shelves have a fixed slope there (``q`` is kept but not heard); low and high pass take ``q`` as a plain
quality factor (0.71 is a Butterworth response); notches have no gain.
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import Field, field_validator

from sonara.schemas.common import Schema, UTCDateTime

MAX_BANDS = 16
GAIN_DB = 24.0
PREAMP_MIN_DB, PREAMP_MAX_DB = -24.0, 12.0
FREQ_MIN_HZ, FREQ_MAX_HZ = 20.0, 20_000.0
Q_MIN, Q_MAX = 0.1, 20.0
NAME_MAX = 60

BandType = Literal["peaking", "lowshelf", "highshelf", "lowpass", "highpass", "notch"]
TrackEqMode = Literal["replace", "layer"]


class EqBand(Schema):
    type: BandType
    freq: float = Field(ge=FREQ_MIN_HZ, le=FREQ_MAX_HZ)
    gain: float = Field(default=0.0, ge=-GAIN_DB, le=GAIN_DB)
    q: float = Field(default=0.71, ge=Q_MIN, le=Q_MAX)
    enabled: bool = True

    @field_validator("freq")
    @classmethod
    def _freq(cls, value: float) -> float:
        return round(value, 1)

    @field_validator("gain")
    @classmethod
    def _gain(cls, value: float) -> float:
        return round(value, 2)

    @field_validator("q")
    @classmethod
    def _q(cls, value: float) -> float:
        return round(value, 3)


class EqChain(Schema):
    """Bands in the order they're applied, and a preamp in dB."""

    bands: list[EqBand] = Field(default_factory=list, max_length=MAX_BANDS)
    preamp_db: float = Field(default=0.0, ge=PREAMP_MIN_DB, le=PREAMP_MAX_DB)

    @field_validator("preamp_db")
    @classmethod
    def _preamp(cls, value: float) -> float:
        return round(value, 2)


class EqSettings(EqChain):
    """The default EQ in ``preferences.playback.eq``: a chain plus the switches that apply to every EQ."""

    enabled: bool = True
    auto_gain: bool = False


# --- presets ---------------------------------------------------------------------------------------------------


class EqPresetIn(EqChain):
    name: str = Field(min_length=1, max_length=NAME_MAX)


class EqPresetUpdateIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=NAME_MAX)
    bands: list[EqBand] | None = Field(default=None, max_length=MAX_BANDS)
    preamp_db: float | None = Field(default=None, ge=PREAMP_MIN_DB, le=PREAMP_MAX_DB)


class EqPresetOut(Schema):
    id: uuid.UUID
    name: str
    preamp_db: float
    bands: list[EqBand]
    created_at: UTCDateTime
    updated_at: UTCDateTime


# --- songs' own EQ ---------------------------------------------------------------------------------------------


class TrackEqIn(EqChain):
    mode: TrackEqMode


class TrackEqOut(Schema):
    track_id: uuid.UUID
    mode: TrackEqMode
    preamp_db: float
    bands: list[EqBand]
    updated_at: UTCDateTime
