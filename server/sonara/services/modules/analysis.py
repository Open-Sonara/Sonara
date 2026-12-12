"""Audio analysis results from modules (``analysis:write``): tempo, key, energy, labels… with their provenance.

How results and conflicts are handled:

* Each module has its own result per track (``module_analysis_results``), with the module's id and version and
  when it was stored. A module replaces only its own result; two modules never overwrite each other.
* Sonara's own analysis (``audio_features``) is never changed by a module and stays what Sonara uses (smart
  playlists, mixes, transitions, the waveform). A module's values are shown beside Sonara's, labelled with the
  module, and where both have a value that differs noticeably the difference is listed (``conflicts``) instead of
  being resolved silently.
* Results stay when the module is unregistered, unless its data is removed too.
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound
from sonara.models import AudioFeatures, Module, ModuleAnalysisResult, Track, User

# Values compared with Sonara's own analysis: (Sonara's field, how far apart counts as a conflict).
COMPARED: dict[str, tuple[str, float]] = {"bpm": ("bpm", 2.0), "key": ("musical_key", 0.0), "mode": ("mode", 0.0),
                                          "energy": ("energy", 0.15), "danceability": ("danceability", 0.15),
                                          "loudness_lufs": ("loudness_lufs", 1.5)}  # fmt: skip


class AnalysisValues(BaseModel):
    """What a module may store. Every field is optional; unknown fields are refused."""

    model_config = ConfigDict(extra="forbid")

    bpm: float | None = Field(default=None, ge=20, le=400)
    key: str | None = Field(default=None, pattern=r"^[A-G](#|b)?$")
    mode: str | None = Field(default=None, pattern=r"^(major|minor)$")
    energy: float | None = Field(default=None, ge=0, le=1)
    danceability: float | None = Field(default=None, ge=0, le=1)
    valence: float | None = Field(default=None, ge=0, le=1)
    acousticness: float | None = Field(default=None, ge=0, le=1)
    instrumentalness: float | None = Field(default=None, ge=0, le=1)
    speechiness: float | None = Field(default=None, ge=0, le=1)
    loudness_lufs: float | None = Field(default=None, ge=-70, le=10)
    confidence: float | None = Field(default=None, ge=0, le=1)
    labels: list[str] = Field(
        default_factory=list, max_length=20
    )  # genres, moods, instruments… (an AI classifier)
    extra: dict[str, str | float | int | bool] = Field(default_factory=dict, max_length=20)

    @field_validator("labels")
    @classmethod
    def _labels(cls, value: list[str]) -> list[str]:
        out = []
        for label in value:
            text = label.strip()
            if not text or len(text) > 60:
                raise ValueError("labels: 1 to 60 characters each")
            if text not in out:
                out.append(text)
        return out

    @field_validator("extra")
    @classmethod
    def _extra(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key, item in value.items():
            if not (1 <= len(key) <= 40) or (isinstance(item, str) and len(item) > 200):
                raise ValueError("extra: names of 1 to 40 characters, text values up to 200")
        return value

    def stored(self) -> dict[str, Any]:
        return {k: v for k, v in self.model_dump().items() if v not in (None, [], {})}


def _module_of(db: Session, user: User) -> Module:
    from sonara.services.modules.service import granted, module_for_service_user

    module = module_for_service_user(db, user.id)
    if module is None or module.status != "enabled" or "analysis:write" not in granted(db, module.id):
        raise Forbidden("Only modules granted analysis:write can store analysis results.")
    return module


def _track(db: Session, track_id: uuid.UUID) -> Track:
    track = db.get(Track, track_id)
    if track is None or track.deleted_at is not None:  # Phase 40: a recording in the recycle bin is gone
        raise NotFound("Track not found.")
    return track


def store(db: Session, user: User, track_id: uuid.UUID, values: AnalysisValues) -> dict[str, Any]:
    """Store (or replace) the calling module's result for a track."""
    module = _module_of(db, user)
    track = _track(db, track_id)
    row = db.get(ModuleAnalysisResult, (module.id, track.id))
    if row is None:
        row = ModuleAnalysisResult(module_id=module.id, track_id=track.id, module_version=module.version,
                                   values=values.stored())  # fmt: skip
        db.add(row)
    else:
        row.values, row.module_version = values.stored(), module.version
    db.flush()
    db.refresh(row)
    return out(db, row, {module.id: module.name}, _sonara(db, track))


def remove(db: Session, user: User, track_id: uuid.UUID) -> None:
    module = _module_of(db, user)
    db.execute(delete(ModuleAnalysisResult).where(ModuleAnalysisResult.module_id == module.id,
                                                  ModuleAnalysisResult.track_id == track_id))  # fmt: skip


def _sonara(db: Session, track: Track) -> AudioFeatures | None:
    if track.primary_audio_file_id is None:
        return None
    features = db.get(AudioFeatures, track.primary_audio_file_id)
    return features if features is not None and features.status == "ok" else None


def conflicts(values: dict[str, Any], features: AudioFeatures | None) -> list[dict[str, Any]]:
    """Where the module and Sonara's own analysis both have a value and they differ (Sonara's is the one used)."""
    if features is None:
        return []
    out = []
    for name, (field, tolerance) in COMPARED.items():
        mine, theirs = values.get(name), getattr(features, field, None)
        if mine is None or theirs is None:
            continue
        differs = abs(float(mine) - float(theirs)) > tolerance if tolerance else str(mine) != str(theirs)
        if differs:
            out.append({"field": name, "module": mine, "sonara": theirs})
    return out


def out(
    db: Session, row: ModuleAnalysisResult, names: dict[str, str], features: AudioFeatures | None
) -> dict[str, Any]:
    return {"module_id": row.module_id, "module": names.get(row.module_id, row.module_id),
            "module_version": row.module_version, "values": row.values,
            "conflicts": conflicts(row.values, features), "updated_at": row.updated_at}  # fmt: skip


def for_track(db: Session, track_id: uuid.UUID) -> list[dict[str, Any]]:
    """Every module's result for a track, with what differs from Sonara's own analysis."""
    track = _track(db, track_id)
    rows = list(db.scalars(select(ModuleAnalysisResult).where(ModuleAnalysisResult.track_id == track.id)
                           .order_by(ModuleAnalysisResult.module_id)))  # fmt: skip
    if not rows:
        return []
    names = dict(
        db.execute(select(Module.id, Module.name).where(Module.id.in_([r.module_id for r in rows]))).all()
    )
    features = _sonara(db, track)
    return [out(db, r, {str(k): str(v) for k, v in names.items()}, features) for r in rows]
