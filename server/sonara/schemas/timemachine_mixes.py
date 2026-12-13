"""Request bodies of the Time Machine routes owned by BM (mixes): soundtracks, On This Day, presets and approved
substitutions. A soundtrack's configuration itself is validated by ``services/timemachine/strategies.MixConfig`` (one
message per field)."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from sonara.services.timemachine.strategies import MAX_SEED, MAX_TRACKS

__all__ = [
    "MixRegenerateIn",
    "MixSaveIn",
    "MixUpdateIn",
    "OnThisDaySaveIn",
    "PresetCreateIn",
    "SubstitutionIn",
]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MixRegenerateIn(_In):
    seed: int | None = Field(
        default=None,
        ge=0,
        le=MAX_SEED,
        description="Leave out for the configuration's seed, or a new one without it",
    )


class MixUpdateIn(_In):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    dynamic: bool | None = None
    refresh: Literal["daily", "weekly", "monthly"] | None = None


class MixSaveIn(_In):
    snapshot: int | None = Field(default=None, ge=1, description="The snapshot number (default: the latest)")
    name: str | None = Field(default=None, min_length=1, max_length=200)


class OnThisDaySaveIn(_In):
    date: dt.date | None = None
    window: int | None = Field(default=None, ge=0, le=7)
    include_nearby: bool = False
    max_tracks: int = Field(default=50, ge=1, le=MAX_TRACKS)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    save_playlist: bool = False
    playlist_name: str | None = Field(default=None, min_length=1, max_length=200)


class PresetCreateIn(_In):
    playlist: bool = True


class SubstitutionIn(_In):
    recording_key: str = Field(min_length=3, max_length=80)
    track_id: uuid.UUID
